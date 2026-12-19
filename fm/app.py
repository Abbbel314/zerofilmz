"""应用状态机：浏览 / 预览 / 文本 / 菜单 / 对话框 / 进度。"""
import io
import os
import shutil
import signal
import subprocess
import threading
import time

from PIL import Image, ImageDraw

from . import config, fsmodel, imaging, media, smb, synodsm, updater, version
from .render import W, H, ROWS, Renderer

# 输入框允许的字符。必须覆盖 smb.validate 会放行的全部：
#   NFS 导出路径要 `/`（必须 / 开头）、SMB 子目录要 `/`、Windows 隐藏共享要 `$`、
#   群晖用户常带 `@`。之前这里没有 / : @ \ ，导致 NFS 路径根本敲不进去。
INPUT_CHARS = " ._-/\\:@$()[]&+,'\""

# 密码字段额外放行的一批。全局 INPUT_CHARS 不敢放开（有的字符串最终要进命令行），
# 但密码只走 argv / stdin，不过 shell，所以宽一点是安全的。
# NAS 密码里 ! # % ^ * = ~ | ; ? { } 太常见了，不放进去就是「密码根本敲不完」。
PASSWORD_CHARS = INPUT_CHARS + "!#%^*=~|;?{}<>\""


class App:
    def __init__(self, cfg, renderer, display, reader):
        self.cfg = cfg
        self.R = renderer
        self.disp = display
        self.kb = reader
        self.ignore = set(cfg.get("ignore", []))

        self.roots = [{"name": r.get("name", "存储"), "path": os.path.expanduser(r.get("path", "~"))}
                      for r in cfg.get("roots", [])]
        # 默认主页是 /home/abbbel；电脑/模拟器上没这个目录就退回当前用户家目录，
        # 免得开发时一启动就是「目录不存在」。
        if self.roots and self.roots[0]["name"] == "abbbel" and not os.path.isdir(self.roots[0]["path"]):
            self.roots[0]["path"] = os.path.expanduser("~")
        # 不存在的存储位置直接丢掉（旧配置里 ~/nas/* 那些目录没有，列表里全是空项）
        self.roots = [r for r in self.roots if os.path.isdir(r["path"])]
        if not self.roots:
            self.roots = [{"name": "本机", "path": os.path.expanduser("~")}]
        self.root_idx = 0
        self.root_scroll = 0

        self.mode = "browse"
        self.running = True
        self.media = media.MediaPlayer(cfg)
        self._audio_list = []
        self._audio_idx = 0
        self.audio_name = ""
        self.audio_album = ""
        self.player_line = ""
        self._video_proc = None       # 视频播放器进程（非阻塞启动，Esc 要能杀掉）
        self._last_media_tick = 0.0
        self._last_clock = ""

        self.dirty = True
        self.fixed_time = cfg.get("_fixed_time")

        self.path = self.roots[0]["path"]
        self.entries = []
        self.error = None
        self.cursor = 0
        self.scroll = 0
        self.sort_mode = "name"
        self.sort_rev = False
        self.jump_text = ""

        self.message = ""
        self.message_tone = "normal"
        self.message_until = 0.0

        self.viewer_img = None
        self.viewer_name = ""
        self.viewer_counter = ""
        self.viewer_status = ""
        self.viewer_zoom = 1.0        # 图片放大倍率，1.0 = 原图适配屏幕；i / o 调整
        # 放大时的画面位置，0..1 归一化（0=最左/上，0.5=居中，1=最右/下）
        self.viewer_pan_x = 0.5
        self.viewer_pan_y = 0.5
        self._viewer_list = []
        self._viewer_idx = 0
        # 图片后台解码：{token, img, err, done}；token 变了旧结果直接丢，翻页不卡界面
        self._viewer_job = None
        self._viewer_token = 0
        self._dsm_clients = {}           # (host, port, user) -> DsmClient，缩略图复用登录会话
        self._dsm_lock = threading.Lock()

        self.text_lines = []
        self.text_scroll = 0

        self.dialog_title = ""
        self.dialog_lines = []
        self.dialog_buttons = []
        self.dialog_idx = 0
        self.dialog_action = None

        self.input_prompt = ""
        self.input_text = ""
        self.input_action = None
        self.input_focus = True
        self.input_chars = INPUT_CHARS

        self.menu_items = []
        self.menu_idx = 0
        self.menu_scroll = 0
        self.menu_title = ""

        self.root_cursor = 0

        # ---- SMB 连接
        self.shares = smb.load_shares()
        self.smb_cursor = 0
        self.smb_scroll = 0
        self.form_share = None
        self.form_field = 0
        self.form_is_new = True
        self.form_scroll = 0
        self.type_cursor = 0
        self.type_scroll = 0
        # 电脑模拟器：能配连接，但没法真 mount —— 提示要说实话
        self.sim = (os.environ.get("ZEROFILMZ_SIM") or os.environ.get("CPZ_SIM")) == "1"
        self.input_back = "browse"
        self._ui_base = "browse"
        self.busy_label = ""
        self.sync_smb_roots()

        self.info_title = ""
        self.info_kind = "file"
        self.info_rows = []

        # 剪贴板：{"path": 源完整路径, "name": 显示名, "cut": True/False}
        # 只存路径不搬数据，粘贴时才真动手；跨存储位置（本机↔NAS）也能用。
        self.clipboard = None

        # 在线更新：后台线程干活，主线程 tick() 收结果，避免联网卡界面
        self._update_job = None          # {"kind":..., "state":..., "result":..., "err":...}
        self._update_info = None         # check 命中的新版本信息
        # 长按 ESC 退出的倒计时状态：None 或 (已按秒数, 总秒数)
        self._hold_esc = None

        self.progress = 0.0
        self.progress_label = ""

        self.reload()

    # ---------------------------------------------------------------- 数据

    def clock(self):
        if self.jump_text:
            return "/" + self.jump_text
        if self.fixed_time:
            return self.fixed_time
        return time.strftime("%H:%M")

    def title(self):
        root = self.roots[self.root_idx]
        rel = os.path.relpath(self.path, root["path"]) if self.path.startswith(root["path"]) else ""
        if rel in (".", ""):
            return root["name"]
        return root["name"] + " / " + rel.replace(os.sep, " / ")

    def current(self):
        if 0 <= self.cursor < len(self.entries):
            return self.entries[self.cursor]
        return None

    def sync_smb_roots(self):
        """把已挂载的 SMB 连接并进「存储位置」列表。"""
        self.roots = [r for r in self.roots if not r.get("_smb")]
        for sh in self.shares:
            mp = smb.mountpoint_of(sh)
            if smb.is_mounted(mp):
                self.roots.append({"name": smb.display_name(sh), "path": mp, "_smb": True})
        if not self.roots:
            self.roots = [{"name": "本机", "path": os.path.expanduser("~")}]
        if self.root_idx >= len(self.roots):
            self.root_idx = len(self.roots) - 1

    def reload(self):
        self.entries, self.error = fsmodel.scan(self.path, self.ignore)
        self.entries = fsmodel.sort_entries(self.entries, self.sort_mode, self.sort_rev)
        if self.cursor >= len(self.entries):
            self.cursor = max(0, len(self.entries) - 1)
        self.scroll = min(self.scroll, max(0, len(self.entries) - ROWS))
        self.ensure_visible()

    def ensure_visible(self):
        if self.cursor < self.scroll:
            self.scroll = self.cursor
        if self.cursor >= self.scroll + ROWS:
            self.scroll = self.cursor - ROWS + 1

    def notify(self, text, tone="normal", secs=2.0):
        self.message = text
        self.message_tone = tone
        self.message_until = time.time() + secs

    # ------------------------------------------------------------ 外观

    THEME_CYCLE = ("auto", "dark", "light")
    THEME_LABEL = {"auto": "跟随机器", "dark": "深色", "light": "浅色"}

    def toggle_theme(self):
        """fn+P(F12)：跟随机器 → 深色 → 浅色 → 跟随机器，立即生效并记住。"""
        cur = str(self.cfg.get("appearance") or "auto").lower()
        idx = self.THEME_CYCLE.index(cur) if cur in self.THEME_CYCLE else 0
        nxt = self.THEME_CYCLE[(idx + 1) % len(self.THEME_CYCLE)]
        self.cfg["appearance"] = nxt
        self.cfg["theme_version"] = config.THEME_VERSION
        self.R.refresh_theme(self.cfg)
        tone = "normal"
        try:
            config.save_appearance(nxt)
        except OSError as e:
            tone = "error"
            print("[warn] 保存外观失败:", e)
        self.notify("外观：" + self.THEME_LABEL[nxt], tone, 2.2)

    def footer_actions(self):
        """底部 5 格固定对应机身 4~8 键：第 i 项画在键 (i+4) 正上方，
        所以列表必须按「该键实际执行的动作」摆位，不能再把 ("6","编辑")
        这种带键帽的项顺手排进第 2 格（会画到 5 键上面，和真实键位错位）。"""
        if self.mode == "browse":
            return ["打开", "上级", "预览", "下载", "菜单"]
        if self.mode == "viewer":
            if self.viewer_zoom > 1.0:
                return ["上一张", "下一张", "复位", "下载", "返回"]
            return ["上一张", "下一张", "", "下载", "返回"]
        if self.mode == "audio":
            cap = "继续" if self.media.paused else "暂停"
            return ["上一首", "下一首", ("6", cap), "停止", "停止"]
        if self.mode == "menu":
            return ["选择", "关闭"]
        if self.mode == "roots":
            return ["切换", "关闭"]
        if self.mode == "confirm":
            return ["确认", "取消"]
        if self.mode == "text":
            return ["上滚", "下滚", "下翻", "顶部", "底部"]
        if self.mode == "info":
            return ["", "返回", "", "下载", ""]
        if self.mode == "smb":
            if not self.shares:
                return ["", "返回", "", "", "新建"]
            sh = self.smb_selected()
            mounted = bool(sh) and smb.is_mounted(smb.mountpoint_of(sh))
            return ["断开" if mounted else "连接", "返回", "编辑", "删除", "新建"]
        if self.mode == "smbtype":
            return ["选择", "返回", "", "", ""]
        if self.mode == "smbform":
            return ["编辑", "", "", "保存", "连接"]
        if self.mode == "busy":
            return []
        if self.mode == "help":
            return ["返回"]
        return []

    # ---------------------------------------------------------------- 导航

    def go_home_dir(self):
        """回主页：切到第一个存储位置（设备上就是 /home/abbbel）。"""
        self.switch_root(0)
        self.dirty = True

    def enter_dir(self, path):
        self.path = path
        self.cursor = 0
        self.scroll = 0
        self.jump_text = ""
        self.reload()
        self.mode = "browse"

    def go_up(self):
        root = self.roots[self.root_idx]["path"]
        if os.path.normpath(self.path) == os.path.normpath(root):
            self.open_roots()
            return
        parent = os.path.dirname(os.path.normpath(self.path))
        if not parent or len(parent) < len(os.path.normpath(root)):
            parent = root
        name = os.path.basename(os.path.normpath(self.path))
        self.path = parent
        self.reload()
        for i, e in enumerate(self.entries):
            if e.name == name:
                self.cursor = i
                break
        self.ensure_visible()

    def open_roots(self):
        self.mode = "roots"
        self.root_cursor = self.root_idx
        self.root_scroll = max(0, self.root_cursor - ROWS + 1)

    def switch_root(self, idx):
        self.root_idx = idx
        self.path = self.roots[idx]["path"]
        self.cursor = 0
        self.scroll = 0
        self.reload()
        self.mode = "browse"

    def open_current(self):
        e = self.current()
        if not e:
            return
        full = os.path.join(self.path, e.name)
        if e.is_dir:
            self.enter_dir(full)
            return
        # .deb 不走预览：回车 / 4 / 右键直接弹安装确认，少按一次菜单
        if fsmodel.is_deb(e.name):
            self.ask_deb()
            return
        self.preview(full, e)

    def preview(self, full, e):
        if e.is_dir:
            self.notify("文件夹用 4 键打开")
            return
        if e.kind == "image":
            self._viewer_list = [x.name for x in self.entries if x.kind == "image"]
            try:
                self._viewer_idx = self._viewer_list.index(e.name)
            except ValueError:
                self._viewer_idx = 0
            self.load_viewer()
        elif e.kind == "audio":
            self.open_audio(full, e)
        elif e.kind == "video":
            self.play_video(full)
        elif e.kind == "text":
            self.open_text(full, e.name)
        else:
            self.show_info(e, full)

    # ---------------------------------------------------------------- 音频

    def open_audio(self, full, e):
        """在当前目录的音频里排个播放列表，边听边看界面。"""
        self._audio_list = [x.name for x in self.entries if x.kind == "audio"]
        try:
            self._audio_idx = self._audio_list.index(e.name)
        except ValueError:
            self._audio_list = [e.name]
            self._audio_idx = 0
        self.start_audio()

    def start_audio(self):
        if not self._audio_list:
            self.mode = "browse"
            return
        name = self._audio_list[self._audio_idx]
        full = os.path.join(self.path, name)
        if not self.media.available:
            self.notify("没有播放器：sudo apt install mpv", "error", 3)
            self.mode = "browse"
            self.show_info(self.current() or fsmodel.Entry(name, False, 0, 0, "audio"), full)
            return
        if not self.media.play(full):
            self.notify("播放失败：" + name[:20], "error")
            self.mode = "browse"
            return
        self.audio_name = name
        self.audio_album = os.path.basename(os.path.dirname(full)) or self.cfg_root_name()
        self.mode = "audio"
        self.dirty = True

    def audio_step(self, delta):
        if not self._audio_list:
            return
        self._audio_idx = (self._audio_idx + delta) % len(self._audio_list)
        self.start_audio()

    def audio_next_when_done(self):
        if len(self._audio_list) > 1:
            self.audio_step(1)
        else:
            self.media.stop()
            self.mode = "browse"
            self.notify("播放结束")

    def cfg_root_name(self):
        try:
            return self.roots[self.root_idx]["name"]
        except Exception:
            return ""

    # ---------------------------------------------------------------- 视频

    def play_video(self, full):
        cmd = media.video_command(self.cfg, full, self.media.mpv, self.media.ffplay)
        if not cmd:
            self.notify("没有播放器：sudo apt install mpv ffmpeg", "error", 3)
            self.show_info(self.current(), full)
            return
        self.media.stop()
        self.stop_video()
        self.mode = "player"
        self.player_line = "播放中 · Esc 返回"
        self.dirty = True
        self.draw()
        try:
            # 非阻塞启动：主循环要继续读键盘，否则 Esc 永远送不到应用，视频退不出来。
            # start_new_session 让整条 shell 链（mpv || mpv || ffplay）同属一个进程组，
            # 退出时 killpg 一次带走，不留全屏播放器占着 /dev/fb0。
            self._video_proc = subprocess.Popen(
                cmd, shell=True, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
        except Exception as ex:
            self.notify("播放器启动失败：" + str(ex)[:30], "error")
            self.mode = "browse"
            self.dirty = True

    def stop_video(self):
        """杀掉视频播放器进程组（Esc / 退出应用 / 冒烟测试都走这里）。"""
        proc = self._video_proc
        self._video_proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                killpg = getattr(os, "killpg", None)
                if killpg:
                    try:
                        killpg(proc.pid, signal.SIGTERM)
                    except OSError:
                        proc.terminate()
                else:
                    proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    if killpg:
                        try:
                            killpg(proc.pid, signal.SIGKILL)
                        except OSError:
                            pass
                    try:
                        proc.kill()
                    except Exception:
                        pass
        except Exception:
            pass

    # ---------------------------------------------------------------- 外部播放器

    def play(self, full):
        """兼容旧接口：配置了 player 就用它，否则返回 False。"""
        tpl = (self.cfg.get("player") or "").strip()
        if not tpl:
            return False
        cmd = tpl.replace("{file}", "'" + full.replace("'", "'\\''") + "'")
        try:
            subprocess.call(cmd, shell=True)
        except Exception as ex:
            self.notify("播放器启动失败：" + str(ex)[:30], "error")
            return False
        self.dirty = True
        return True

    # ---------------------------------------------------------------- 图片

    def load_viewer(self):
        """进入/翻页到某张图：后台线程解码；缓存/EXIF 缩略图能先垫一张低清预览。"""
        self.mode = "viewer"
        self.viewer_img = None
        self.viewer_status = "加载中…"
        self.viewer_zoom = 1.0       # 每次进图/翻页回到适配屏幕，免得上一张的放大倍率串过来
        self.viewer_pan_x = 0.5
        self.viewer_pan_y = 0.5
        name = self._viewer_list[self._viewer_idx]
        self.viewer_name = name
        self.viewer_counter = "%d/%d" % (self._viewer_idx + 1, len(self._viewer_list))
        full = os.path.join(self.path, name)
        self._viewer_token += 1
        token = self._viewer_token
        job = {"token": token, "img": None, "preview": None, "err": None, "done": False}
        self._viewer_job = job
        self.dirty = True

        def work():
            try:
                hit = imaging.cached_thumb(full, (W, H))
                if hit is None:
                    # 首次打开：先抠 JPEG 内嵌 EXIF 缩略图（只读文件头，快）垫屏
                    job["preview"] = imaging.exif_thumb(full, (W, H))
                    hit = self._viewer_full(full)
                job["img"] = hit
            except Exception as ex:
                job["err"] = str(ex)[:40]
            finally:
                job["done"] = True

        threading.Thread(target=work, daemon=True).start()

    def _viewer_full(self, full):
        """清晰版：群晖照片优先服务器缩略图，其余走本地降采样 + 缓存。"""
        raw = self._syno_thumb(full)
        if raw:
            try:
                im = Image.open(io.BytesIO(raw))
                im.load()
                im = imaging.fit(im, (W, H))
                imaging.store_thumb(full, im)
                return im
            except Exception:
                pass
        return imaging.load_thumb(full, (W, H))

    def _syno_thumb(self, full):
        """若 full 落在群晖(dsm)挂载点里，返回 DSM 缩略图字节；否则/失败返回 None。"""
        try:
            shares = smb.load_shares()
        except Exception:
            return None
        ap = os.path.abspath(full)
        for sh in shares:
            if sh.get("type") != "dsm":
                continue
            mp = os.path.abspath(os.path.expanduser(smb.mountpoint_of(sh)))
            if not (ap == mp or ap.startswith(mp + os.sep)):
                continue
            rel = ap[len(mp):].replace("\\", "/").lstrip("/")
            base = (sh.get("path") or "").strip().strip("/")
            dsm_path = "/" + "/".join([p for p in (base, rel) if p])
            key = (sh.get("host"), sh.get("port"), sh.get("user"))
            with self._dsm_lock:
                client = self._dsm_clients.get(key)
                if client is None:
                    client = synodsm.DsmClient(
                        sh.get("host", ""), sh.get("port") or 0,
                        sh.get("https", True), sh.get("user", ""),
                        sh.get("password", ""), otp=sh.get("otp", ""),
                        device_id=sh.get("device_id", ""))
                    self._dsm_clients[key] = client
                try:
                    return client.get_thumbnail(dsm_path, "medium")
                except Exception:
                    self._dsm_clients.pop(key, None)   # 会话/接口有问题，下次重登
                    return None
        return None

    def _poll_viewer(self):
        """tick() 调：低清预览先亮屏，清晰图到了再替换，成功后预加载下一张。"""
        job = self._viewer_job
        if not job or job["token"] != self._viewer_token:
            return
        if not job.get("done"):
            if job.get("preview") is not None and self.viewer_img is None:
                self.viewer_img = job["preview"]
                self.viewer_status = ""
                self.dirty = True
            return
        self._viewer_job = None
        if job["img"] is not None:
            self.viewer_img = job["img"]
            self.viewer_status = ""
            self._prefetch_viewer()
        elif job.get("preview") is not None:
            self.viewer_img = job["preview"]
            self.viewer_status = ""
        else:
            self.viewer_status = "无法预览：" + (job["err"] or "未知错误")
        self.dirty = True

    def _prefetch_viewer(self):
        """后台预解码下一张，按「下一张」时能直接命中缓存。"""
        n = len(self._viewer_list)
        if n < 2:
            return
        nxt = self._viewer_list[(self._viewer_idx + 1) % n]
        full = os.path.join(self.path, nxt)

        def work():
            try:
                if imaging.cached_thumb(full, (W, H)) is None:
                    self._viewer_full(full)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    def viewer_step(self, delta):
        if not self._viewer_list:
            return
        self._viewer_idx = (self._viewer_idx + delta) % len(self._viewer_list)
        self.load_viewer()

    def viewer_download(self):
        name = self._viewer_list[self._viewer_idx]
        self.download(os.path.join(self.path, name))

    # ---------------------------------------------------------------- 文本

    def open_text(self, full, name):
        try:
            with open(full, "rb") as f:
                raw = f.read(256 * 1024)
        except OSError as e:
            self.notify("读不了：" + str(e), "error")
            return
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            try:
                text = raw.decode("gbk")
            except UnicodeDecodeError:
                text = raw.decode("utf-8", "replace")
        self.viewer_name = name
        self.text_lines = self._wrap(text)
        self.text_scroll = 0
        self.mode = "text"

    def _wrap(self, text):
        limit = W - 20
        out = []
        for para in text.replace("\r\n", "\n").replace("\t", "  ").split("\n"):
            if not para:
                out.append("")
                continue
            cur = ""
            for ch in para:
                if self.R.textlength(cur + ch, 13) > limit:
                    out.append(cur)
                    cur = ch
                else:
                    cur += ch
            out.append(cur)
        return out

    def text_rows(self):
        return max(1, (H - 30 - 30 - 6) // 15)

    def text_percent(self):
        total = max(1, len(self.text_lines) - self.text_rows())
        return "%d%%" % min(100, int(self.text_scroll * 100 / total))

    # ---------------------------------------------------------------- 信息

    def show_info(self, e, full):
        self.mode = "info"
        self.info_kind = e.kind
        self.info_title = getattr(e, "disp", e.name)
        self.info_rows = [
            ("大小", e.size_text or "-"),
            ("修改", fsmodel.format_time(e.mtime)),
            ("类型", {"video": "视频", "audio": "音频", "pdf": "PDF",
                      "deb": "安装包", "file": "文件"}.get(e.kind, e.kind)),
            ("路径", os.path.dirname(full).replace(os.path.expanduser("~"), "~")),
        ]

    # ---------------------------------------------------------------- 对话框

    def ask(self, title, lines, buttons, action):
        self.mode = "confirm"
        self.dialog_title = title
        self.dialog_lines = lines
        self.dialog_buttons = buttons
        self.dialog_idx = 0
        self.dialog_action = action

    def ask_input(self, title, initial, action, back="browse", chars=None):
        self.mode = "input"
        self.input_back = back
        self.dialog_title = title
        self.input_original = initial
        self.input_text = initial
        self.input_action = action
        self.input_focus = True
        self.input_chars = chars or INPUT_CHARS

    # ---------------------------------------------------------------- 动作

    def download(self, full=None):
        e = self.current()
        if full is None:
            if not e or e.is_dir:
                self.notify("只能下载文件")
                return
            full = os.path.join(self.path, e.name)
        dl = os.path.expanduser(self.cfg.get("download_dir", "~/Downloads"))
        try:
            os.makedirs(dl, exist_ok=True)
        except OSError:
            dl = os.path.expanduser("~")
        dest = os.path.join(dl, os.path.basename(full))
        self.mode = "progress"
        self.progress = 0.0
        self.progress_label = "下载 " + os.path.basename(full)
        self.dirty = True
        self.draw()
        try:
            final = fsmodel.copy_with_progress(full, dest, self._on_progress)
            self.notify("已存到 " + final.replace(os.path.expanduser("~"), "~"), "ok", 3)
        except Exception as ex:
            self.notify("下载失败：" + str(ex)[:36], "error", 3)
        self.mode = "browse"
        self.dirty = True

    def _on_progress(self, p):
        self.progress = p
        self.dirty = True
        if int(p * 100) % 4 == 0:
            self.draw()

    # ---------------------------------------------------------------- 侧载安装

    def ask_deb(self):
        """装包=提权执行任意代码，所以必须先确认来源。"""
        e = self.current()
        if not e or e.is_dir:
            self.mode = "browse"
            self.notify("先选中一个 .deb 文件")
            return
        if not fsmodel.is_deb(e.name):
            self.mode = "browse"
            self.notify("只能装 .deb 安装包")
            return
        name = e.name
        if len(name) > 24:
            name = name[:23] + "…"
        self.ask("安装到本机",
                 [name, "%s · 装完在主页可见" % (e.size_text or "-")],
                 ["取消", "安装"],
                 lambda ok: self.do_deb_install() if ok else self._back_to_browse())

    def do_deb_install(self):
        e = self.current()
        if not e:
            self._back_to_browse()
            return
        full = os.path.join(self.path, e.name)
        self.mode = "browse"
        if self.sim:
            self.notify("模拟器里不执行安装", "error", 3)
            return

        # 先落到本机：NAS 若是 fuse 挂载，root 未必读得到；顺带也留个重装副本
        inst_dir = os.path.join(os.path.expanduser("~"), ".cache", "zerofilmz", "install")
        try:
            os.makedirs(inst_dir, exist_ok=True)
        except OSError as ex:
            self.notify("建不了缓存目录：" + str(ex)[:24], "error", 3)
            return
        local = os.path.join(inst_dir, os.path.basename(full))

        self.mode = "progress"
        self.progress = 0.0
        self.progress_label = "取包 " + e.name[:20]
        self.dirty = True
        self.draw()
        try:
            if os.path.exists(local):
                os.remove(local)
            fsmodel.copy_with_progress(full, local, self._on_progress)
        except Exception as ex:
            self.mode = "browse"
            self.dirty = True
            self.notify("复制失败：" + str(ex)[:32], "error", 3)
            return

        self.progress = 1.0
        self.progress_label = "安装中，别断电…"
        self.dirty = True
        self.draw()

        ok, msg = self._install_local_deb(local)
        self.mode = "browse"
        self.dirty = True
        if ok:
            try:
                os.remove(local)
            except OSError:
                pass
            self.notify("已装 " + msg[:26] + "，回主页看", "ok", 4)
        else:
            # 包留着，排查时不用再从 NAS 拉一遍
            self.notify("装失败：" + msg[:34], "error", 5)

    def _install_local_deb(self, local):
        """调 sudo helper 装一个已在 cache 目录里的 deb，返回 (成功, 文案)。

        do_deb_install 和在线更新共用这一段，保证权限/校验链路只有一份。
        """
        out = ""
        try:
            p = subprocess.run(["sudo", "-n", "/usr/sbin/zerofilmz-deb-install", local],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=300)
            out = (p.stdout or b"").decode("utf-8", "replace")
        except FileNotFoundError:
            out = "ERR 缺 zerofilmz-deb-install，重跑 install.sh"
        except subprocess.TimeoutExpired:
            out = "ERR 超时 300 秒，用 dpkg -l 查状态"
        except Exception as ex:
            out = "ERR " + str(ex)[:60]

        ok_line, err_line = "", ""
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("OK "):
                ok_line = line[3:]
            elif line.startswith("ERR "):
                err_line = line[4:]

        if not ok_line and not err_line:
            # sudo 自己报的错（免密没配、脚本没装）没有 OK/ERR 前缀
            if "password is required" in out:
                err_line = "sudo 免密没配好，重跑 install.sh"
            else:
                tail = [l.strip() for l in out.splitlines() if l.strip()]
                err_line = tail[-1] if tail else "没有任何输出"

        return (bool(ok_line) and not err_line), (ok_line or err_line)

    # ---------------------------------------------------------------- 在线更新

    def check_update(self):
        """菜单「检查更新」：开后台线程查 GitHub Release，不卡界面。"""
        if self.sim:
            self.notify("模拟器里不查更新", "error", 3)
            return
        if self._update_job and self._update_job.get("state") == "running":
            self.notify("正在检查，请稍候")
            return
        self.mode = "busy"
        self.busy_label = "检查更新…（Esc 取消）"
        self.dirty = True
        job = {"kind": "check", "state": "running", "result": None, "err": None,
               "cancel": False}
        self._update_job = job

        def work():
            try:
                job["result"] = updater.check(version.APP_VERSION)
            except Exception as ex:
                job["err"] = str(ex)[:80]
            finally:
                job["state"] = "done"

        threading.Thread(target=work, daemon=True).start()

    def cancel_update(self):
        """更新检查/下载中按 Esc：放弃当前任务，后台线程结果直接丢弃。"""
        job = self._update_job
        if not job:
            return
        job["cancel"] = True
        self._update_job = None
        self.mode = "browse"
        self.dirty = True
        self.notify("已取消更新", "ok", 2)

    def start_update(self, info):
        """确认后：开后台线程下载新 deb 到 cache 目录。"""
        cache = os.path.join(os.path.expanduser("~"), ".cache", "zerofilmz", "install")
        self.mode = "progress"
        self.progress = 0.0
        self.progress_label = "下载 " + info["version"] + "（Esc 取消）"
        self.dirty = True
        self.draw()
        job = {"kind": "download", "state": "running", "result": None, "err": None,
               "path": None, "cancel": False}
        self._update_job = job

        def on_prog(p):
            job["progress"] = p

        def work():
            try:
                path = updater.download(info["url"], cache, on_prog,
                                        should_cancel=lambda: bool(job.get("cancel")))
                job["path"] = path
            except updater.Cancelled:
                job["cancel"] = True
            except Exception as ex:
                job["err"] = str(ex)[:80]
            finally:
                job["state"] = "done"

        threading.Thread(target=work, daemon=True).start()

    def _poll_update(self):
        """tick() 调：收后台线程结果并推进界面。"""
        job = self._update_job
        if not job or job.get("state") != "done":
            if job and job.get("kind") == "download" and job.get("progress") is not None:
                self.progress = job["progress"]
                self.dirty = True
            return
        self._update_job = None
        kind = job.get("kind")
        if kind == "check":
            if job["err"]:
                self.mode = "browse"
                self.notify("检查失败：" + job["err"], "error", 4)
            elif not job["result"]:
                self.mode = "browse"
                self.notify("已是最新版本 " + version.APP_VERSION, "ok", 3)
            else:
                info = job["result"]
                self._update_info = info
                size = ("%.1fMB" % (info["size"] / 1048576.0)) if info["size"] else ""
                self.ask("发现新版本",
                         ["当前 %s → 新版本 %s" % (version.APP_VERSION, info["version"]),
                          size + " · 下载后自动安装"],
                         ["稍后", "更新"],
                         lambda ok: self.start_update(info) if ok else self._back_to_browse())
            self.dirty = True
        elif kind == "download":
            self.mode = "browse"
            self.dirty = True
            if job["err"]:
                self.notify("下载失败：" + job["err"], "error", 4)
                return
            path = job.get("path")
            if not path or not os.path.isfile(path):
                self.notify("安装包没找到", "error", 4)
                return
            self.mode = "progress"
            self.progress = 1.0
            self.progress_label = "安装中，别断电…"
            self.dirty = True
            self.draw()
            ok, msg = self._install_local_deb(path)
            self.mode = "browse"
            self.dirty = True
            if ok:
                try:
                    os.remove(path)
                except OSError:
                    pass
                self.notify("已更新到 " + msg[:24], "ok", 5)
            else:
                self.notify("更新失败：" + msg[:34], "error", 5)

    def do_delete(self):
        e = self.current()
        if not e:
            return
        full = os.path.join(self.path, e.name)
        try:
            fsmodel.remove(full)
            self.notify("已删除 " + e.name, "ok")
            self.reload()
        except Exception as ex:
            self.notify("删除失败：" + str(ex)[:36], "error")
        self.mode = "browse"

    def do_rename(self, new_name):
        e = self.current()
        if not e or not new_name or new_name == e.name:
            self.mode = "browse"
            return
        src = os.path.join(self.path, e.name)
        dst = os.path.join(self.path, new_name)
        if os.path.exists(dst):
            self.notify("同名已存在", "error")
            self.mode = "browse"
            return
        try:
            os.rename(src, dst)
            self.notify("已重命名", "ok")
            self.reload()
        except Exception as ex:
            self.notify("重命名失败：" + str(ex)[:36], "error")
        self.mode = "browse"

    def do_mkdir(self, name):
        if not name:
            self.mode = "browse"
            return
        try:
            os.makedirs(os.path.join(self.path, name), exist_ok=False)
            self.notify("已新建文件夹", "ok")
            self.reload()
        except FileExistsError:
            self.notify("同名已存在", "error")
        except Exception as ex:
            self.notify("创建失败：" + str(ex)[:36], "error")
        self.mode = "browse"

    # ---------------------------------------------------------------- 剪贴板

    def clipboard_set(self, cut=False):
        """记下当前选中项，稍后在别的目录粘贴。只存路径，不立刻搬数据。"""
        e = self.current()
        self.mode = "browse"
        if not e:
            self.notify("先选中一个文件或文件夹", "error")
            return
        src = os.path.join(self.path, e.name)
        self.clipboard = {"path": src, "name": e.disp, "cut": cut}
        verb = "剪切" if cut else "复制"
        self.notify("%s “%s” · 到目标目录选粘贴" %
                    (verb, e.disp[:14]), "ok", 2.5)

    def do_paste(self):
        if not self.clipboard:
            self.notify("剪贴板是空的，先复制或剪切", "error")
            return
        src = self.clipboard["path"]
        name = self.clipboard["name"]
        if not os.path.exists(src):
            self.clipboard = None
            self.notify("源文件已不在了", "error", 3)
            return
        dst_dir = os.path.normpath(self.path)
        dst = fsmodel.unique_path(os.path.join(dst_dir, os.path.basename(src)))
        if os.path.isdir(src) and not os.path.islink(src):
            src_abs = os.path.realpath(src)
            dst_abs = os.path.realpath(dst)
            if dst_abs == src_abs or dst_abs.startswith(src_abs + os.sep):
                self.notify("不能粘进文件夹自己里面", "error", 3)
                return
        cut = bool(self.clipboard.get("cut"))
        if cut and os.path.normpath(os.path.dirname(src)) == dst_dir and dst == src:
            self.notify("就在当前目录", "error")
            return

        self.mode = "progress"
        self.progress = 0.0
        self.progress_label = ("移动 " if cut else "粘贴 ") + name[:18]
        self.dirty = True
        self.draw()
        try:
            if cut:
                fsmodel.move_any(src, dst, self._on_progress)
            else:
                fsmodel.copy_any(src, dst, self._on_progress)
        except Exception as ex:
            self.mode = "browse"
            self.dirty = True
            self.notify("粘贴失败：" + str(ex)[:34], "error", 3)
            return
        if cut:
            self.clipboard = None
        self.mode = "browse"
        self.reload()
        self.notify("已%s “%s”" % ("移动" if cut else "粘贴", name[:16]), "ok", 3)

    def cycle_sort(self):
        order = ["name", "time", "size"]
        self.sort_mode = order[(order.index(self.sort_mode) + 1) % 3]
        self.reload()
        self.notify("排序：" + {"name": "名称", "time": "时间", "size": "大小"}[self.sort_mode])

    # ---------------------------------------------------------------- 菜单

    def open_menu(self):
        self.mode = "menu"
        self.menu_title = "菜单"
        # 主页按钮固定第一项；网络共享放第三项：不用滚动就能看见
        items = [("回到主页", ""), ("打开", ""), ("网络共享", ""), ("预览", ""), ("下载到本机", "")]
        # 剪贴板：粘贴项右边显示待粘贴的名字，没内容时显示「空」
        cb = self.clipboard
        items.append(("复制", ""))
        items.append(("剪切", ""))
        items.append(("粘贴", (cb["name"][:10] if cb else "空")))
        # 选中的是 .deb 才给「安装到本机」，免得对图片按出个没意义的选项
        e = self.current()
        if e and not e.is_dir and fsmodel.is_deb(e.name):
            items.append(("安装到本机", ""))
        items += [("新建文件夹", ""), ("重命名", ""), ("删除", ""),
                  ("排序", {"name": "名称", "time": "时间", "size": "大小"}[self.sort_mode]),
                  ("刷新", ""), ("切换存储位置", ""),
                  ("检查更新", version.APP_VERSION)]
        if self.media.playing():
            items.insert(1, ("正在播放", "♪"))
        self.menu_items = items
        self.menu_idx = 0
        self.menu_scroll = 0

    def menu_run(self):
        label = self.menu_items[self.menu_idx][0]
        e = self.current()
        if label == "回到主页":
            self.go_home_dir()
        elif label == "正在播放":
            self.mode = "audio"
        elif label == "打开":
            self.mode = "browse"
            self.open_current()
        elif label == "预览":
            self.mode = "browse"
            if e:
                self.preview(os.path.join(self.path, e.name), e)
        elif label == "下载到本机":
            self.mode = "browse"
            self.download()
        elif label == "复制":
            self.clipboard_set(cut=False)
        elif label == "剪切":
            self.clipboard_set(cut=True)
        elif label == "粘贴":
            self.mode = "browse"
            self.do_paste()
        elif label == "安装到本机":
            self.ask_deb()
        elif label == "新建文件夹":
            self.ask_input("新建文件夹", "", lambda v: self.do_mkdir(v))
        elif label == "重命名":
            if e:
                self.ask_input("重命名", e.name, lambda v: self.do_rename(v))
            else:
                self.mode = "browse"
        elif label == "删除":
            if e:
                self.ask("删除确认", ["真的删除 “%s” 吗？" % e.name, "删除后无法恢复"],
                         ["取消", "删除"], lambda ok: self.do_delete() if ok else self._back_to_browse())
            else:
                self.mode = "browse"
        elif label == "排序":
            self.mode = "browse"
            self.cycle_sort()
        elif label == "刷新":
            self.mode = "browse"
            self.reload()
            self.notify("已刷新")
        elif label == "切换存储位置":
            self.open_roots()
        elif label == "网络共享":
            self.open_smb()
        elif label == "检查更新":
            self.check_update()

    def _back_to_browse(self):
        self.mode = "browse"

    # ---------------------------------------------------------------- 网络共享

    def open_smb(self):
        self.shares = smb.load_shares()
        self.smb_cursor = min(self.smb_cursor, max(0, len(self.shares) - 1))
        self.smb_scroll = max(0, min(self.smb_scroll, self.smb_cursor))
        self.mode = "smb"

    def smb_selected(self):
        if 0 <= self.smb_cursor < len(self.shares):
            return self.shares[self.smb_cursor]
        return None

    def _goto_share(self, share):
        """连接好后直接跳到那个目录。"""
        self.sync_smb_roots()
        mp = smb.mountpoint_of(share)
        for i, r in enumerate(self.roots):
            if os.path.expanduser(r["path"]) == os.path.expanduser(mp):
                self.switch_root(i)
                return True
        return False

    def smb_connect(self):
        share = self.smb_selected()
        if not share:
            self.notify("先按 8 新建一个连接", "error", 2)
            return
        mp = smb.mountpoint_of(share)
        if smb.is_mounted(mp):
            self._goto_share(share)
            self.notify("已连接 " + smb.display_name(share), "ok", 1.5)
            return

        # 电脑上没有 zerofilmz-smb-mount，也没有 root：能存配置但挂不上。
        # 与其甩一句「缺挂载组件」，不如说清楚这是模拟器的正常表现。
        if self.sim:
            self.notify("配置已保存；真挂载要在机器上，电脑只能配", "ok", 3)
            return

        self.mode = "busy"
        self.busy_label = "正在连接 " + smb.display_name(share)
        self.dirty = True
        self.draw()

        ok, msg = smb.mount(share)
        self.sync_smb_roots()
        if ok:
            if share.get("type") == "dsm":
                # 登录成功可能拿到设备令牌（did）、清掉用过的一次性验证码，落盘
                try:
                    smb.save_shares(self.shares)
                except OSError:
                    pass
            self._goto_share(share)
            self.notify(msg, "ok", 2.5)
        else:
            self.mode = "smb"
            self.notify(msg, "error", 4)

    def smb_disconnect(self):
        share = self.smb_selected()
        if not share:
            return
        self.mode = "busy"
        self.busy_label = "正在断开 " + smb.display_name(share)
        self.dirty = True
        self.draw()
        ok, msg = smb.umount(share)
        # 断开后如果正停在这个目录里，退到本机
        mp = os.path.expanduser(smb.mountpoint_of(share))
        self.sync_smb_roots()
        if ok and os.path.expanduser(self.path).startswith(mp):
            self.switch_root(0)
        self.mode = "smb"
        self.notify(msg, "ok" if ok else "error", 2.5)

    def smb_new(self):
        """先选协议类型，再进表单。"""
        self.type_cursor = 0
        self.type_scroll = 0
        self.mode = "smbtype"

    def smb_pick_type(self):
        kind = smb.TYPE_ORDER[self.type_cursor]
        self.form_share = smb.new_share(kind)
        # 新建时直接把光标放在「地址」上：名称可以留空（会用地址自动命名），
        # 地址才是必填项，省得用户以为第一行没填完就不能往下走
        keys = [k for k, _ in smb.fields_of(kind)]
        self.form_field = keys.index("host") if "host" in keys else 0
        self.form_scroll = 0
        self.form_is_new = True
        self.mode = "smbform"

    def smb_edit(self):
        share = self.smb_selected()
        if not share:
            self.smb_new()
            return
        self.form_share = dict(share)
        self.form_field = 0
        self.form_scroll = 0
        self.form_is_new = False
        self.mode = "smbform"

    def smb_ask_delete(self):
        share = self.smb_selected()
        if not share:
            return
        name = smb.display_name(share)
        self.ask("删除连接", ["删除 “%s” ？" % name, "已保存的密码也会一起删掉"],
                 ["取消", "删除"], lambda ok: self.smb_delete(ok))

    def smb_delete(self, ok):
        if not ok:
            self.mode = "smb"
            return
        share = self.smb_selected()
        mp = smb.mountpoint_of(share) if share else ""
        if share and smb.is_mounted(mp):
            smb.umount(share)
        if 0 <= self.smb_cursor < len(self.shares):
            self.shares.pop(self.smb_cursor)
        smb.save_shares(self.shares)
        self.smb_cursor = min(self.smb_cursor, max(0, len(self.shares) - 1))
        self.sync_smb_roots()
        if os.path.expanduser(self.path).startswith(os.path.expanduser(mp or "/nonexistent-smb")):
            self.root_idx = 0
            self.path = self.roots[0]["path"]
            self.reload()
        self.mode = "smb"
        self.notify("已删除连接", "ok", 1.8)

    def smb_fields(self):
        return smb.fields_of(self.form_share or "smb")

    def smb_edit_field(self, delta=0, prefix=""):
        """编辑当前字段：布尔/枚举直接切换，其余弹输入框。

        prefix：在表单里直接敲字时把首字符带进去，免得「打了半天没反应」。
        """
        if not self.form_share:
            return
        fields = self.smb_fields()
        if not fields:
            return
        idx = min(self.form_field, len(fields) - 1)
        key, label = fields[idx]

        if key == "https":
            self.form_share["https"] = not self.form_share.get("https", True)
            return
        if key == "version":
            self.form_share["version"] = "4" if str(self.form_share.get("version")) == "3" else "3"
            return

        cur = self.form_share.get(key, "")
        if key == "port":
            cur = str(cur or "")
        else:
            cur = str(cur or "")
        if prefix:
            cur = cur + prefix

        def apply(v):
            if key == "port":
                try:
                    self.form_share[key] = int(v) if v.strip() else 0
                except ValueError:
                    self.form_share[key] = 0
                    self.notify("端口要填数字", "error", 2)
            else:
                self.form_share[key] = v
            self.mode = "smbform"

        # 密码字段放宽字符集：NAS 密码里 ! # % = 之类太常见，
        # 用全局 INPUT_CHARS 会出现「密码敲到一半打不进去」
        self.ask_input(label, cur, apply, back="smbform",
                       chars=PASSWORD_CHARS if key == "password" else None)

    def smb_field_step(self, delta):
        n = len(self.smb_fields())
        if not n:
            return
        self.form_field = (self.form_field + delta) % n
        if self.form_field < self.form_scroll:
            self.form_scroll = self.form_field
        if self.form_field >= self.form_scroll + ROWS:
            self.form_scroll = self.form_field - ROWS + 1

    def smb_save(self, connect=True):
        share = self.form_share
        if not share:
            self.mode = "smb"
            return
        err = smb.validate(share)
        if err:
            self.notify(err, "error", 3)
            return
        if not (share.get("name") or "").strip():
            share["name"] = smb.display_name(share)

        # 同一个 host/share 视为修改原条目
        idx = None
        for i, ex in enumerate(self.shares):
            if (ex.get("host") == share["host"] and ex.get("path") == share.get("path")
                    and ex.get("type", "smb") == share.get("type", "smb")):
                idx = i
                break
        if idx is None:
            self.shares.append(share)
            self.smb_cursor = len(self.shares) - 1
        else:
            self.shares[idx] = share
            self.smb_cursor = idx
        try:
            smb.save_shares(self.shares)
        except OSError as ex:
            self.notify("保存失败：" + str(ex)[:30], "error", 3)
            return

        self.mode = "smb"
        if connect:
            self.smb_connect()
        else:
            self.notify("已保存", "ok", 1.5)

    # ---------------------------------------------------------------- 按键

    def handle(self, key):
        # 长按 ESC 2 秒退出，任何页面都生效（包括输入框）；按住时有倒计时提示
        if key == "esc_hold":
            self.running = False
            return
        # 空格 = 返回（输入框里空格还是空格字符）
        if key == "space" and self.mode not in ("input", "smbform"):
            key = "esc"
        # 外观切换：9 单击（顺手）/ fn+P(F12)（组合键）。输入框里不放行，
        # 那里 9 是数字。
        if key == "f12" or (key == "9" and self.mode not in ("input", "smbform")):
            self.toggle_theme()
            return
        if self.mode == "browse":
            self.key_browse(key)
        elif self.mode == "menu":
            self.key_menu(key)
        elif self.mode == "roots":
            self.key_roots(key)
        elif self.mode == "confirm":
            self.key_confirm(key)
        elif self.mode == "input":
            self.key_input(key)
        elif self.mode == "viewer":
            self.key_viewer(key)
        elif self.mode == "text":
            self.key_text(key)
        elif self.mode == "audio":
            self.key_audio(key)
        elif self.mode == "player":
            # 视频全屏时主循环仍在跑：Esc / 空格 / 5 / q 都能退出播放器回列表
            if key in ("esc", "5", "q"):
                self.stop_video()
                self.mode = "browse"
                self.dirty = True
        elif self.mode == "info":
            if key in ("esc", "backspace", "left", "5"):
                self.mode = "browse"
            elif key in ("7", "enter"):
                self.download()
        elif self.mode == "help":
            self.mode = "browse"
        elif self.mode == "progress":
            # 在线更新下载中：Esc 取消（普通下载/装包的 progress 不受影响）
            if key in ("esc", "5") and self._update_job \
                    and self._update_job.get("kind") == "download":
                self.cancel_update()
        elif self.mode == "smb":
            self.key_smb(key)
        elif self.mode == "smbtype":
            self.key_smbtype(key)
        elif self.mode == "smbform":
            self.key_smbform(key)
        elif self.mode == "busy":
            # 在线更新检查中：Esc 取消（SMB 连接的 busy 不受影响）
            if key in ("esc", "5") and self._update_job \
                    and self._update_job.get("kind") == "check":
                self.cancel_update()

    def key_browse(self, key):
        if key in ("up", "f"):
            # 第一项按上 → 回绕到最后一项
            if self.cursor == 0 and self.entries:
                self.cursor = len(self.entries) - 1
            else:
                self.cursor = max(0, self.cursor - 1)
            self.ensure_visible()
        elif key in ("down", "x"):
            # 最后一项按下 → 回绕到第一项
            if self.entries and self.cursor >= len(self.entries) - 1:
                self.cursor = 0
            else:
                self.cursor = min(len(self.entries) - 1, self.cursor + 1)
            self.ensure_visible()
        elif key in ("pageup", "z"):
            self.cursor = max(0, self.cursor - ROWS)
            self.ensure_visible()
        elif key in ("pagedown", "c"):
            self.cursor = min(len(self.entries) - 1, self.cursor + ROWS)
            self.ensure_visible()
        elif key in ("enter", "right", "4"):
            self.open_current()
        elif key in ("esc", "backspace", "left", "5"):
            if self.jump_text:
                self.jump_text = ""
            else:
                self.go_up()
        elif key == "6":
            e = self.current()
            if e:
                self.preview(os.path.join(self.path, e.name), e)
        elif key == "7":
            self.download()
        elif key == "8":
            self.open_menu()
        elif key == "tab":
            self.open_roots()
        elif key in ("f1", "?"):
            self.mode = "help"
        elif len(key) == 1 and (key.isalnum() or key in "._-"):
            self.jump_text += key.lower()
            for i, e in enumerate(self.entries):
                if e.name.lower().startswith(self.jump_text):
                    self.cursor = i
                    self.ensure_visible()
                    break
            self.message_until = time.time() + 1.2

    def key_menu(self, key):
        if key in ("up", "f"):
            # 菜单第一项按上 → 跳到最后一项（「检查更新」），省得逐行挪
            if self.menu_idx == 0 and self.menu_items:
                self.menu_idx = len(self.menu_items) - 1
            else:
                self.menu_idx = max(0, self.menu_idx - 1)
        elif key in ("down", "x"):
            # 最后一项按下 → 回绕到第一项
            if self.menu_items and self.menu_idx >= len(self.menu_items) - 1:
                self.menu_idx = 0
            else:
                self.menu_idx = min(len(self.menu_items) - 1, self.menu_idx + 1)
        elif key in ("pageup", "z"):
            # 整页上翻
            self.menu_scroll = max(0, self.menu_scroll - ROWS)
            self.menu_idx = min(self.menu_idx, self.menu_scroll)
        elif key in ("pagedown", "c"):
            # 整页下翻（不超出末项）
            max_scroll = max(0, len(self.menu_items) - ROWS)
            self.menu_scroll = min(max_scroll, self.menu_scroll + ROWS)
            self.menu_idx = max(self.menu_idx, self.menu_scroll)
            self.menu_idx = min(self.menu_idx, max(0, len(self.menu_items) - 1))
        elif key in ("enter", "4"):
            self.menu_run()
            return
        elif key in ("esc", "5"):
            self.mode = "browse"
            return
        if self.menu_idx < self.menu_scroll:
            self.menu_scroll = self.menu_idx
        if self.menu_idx >= self.menu_scroll + ROWS:
            self.menu_scroll = self.menu_idx - ROWS + 1

    def key_smbtype(self, key):
        n = len(smb.TYPE_ORDER)
        if key in ("up", "f", "left", "z"):
            self.type_cursor = (self.type_cursor - 1) % n
        elif key in ("down", "x", "right", "c"):
            self.type_cursor = (self.type_cursor + 1) % n
        elif key in ("enter", "4"):
            self.smb_pick_type()
            return
        elif key in ("esc", "5"):
            self.mode = "smb"
            return
        if self.type_cursor < self.type_scroll:
            self.type_scroll = self.type_cursor
        if self.type_cursor >= self.type_scroll + ROWS:
            self.type_scroll = self.type_cursor - ROWS + 1

    def key_smb(self, key):
        n = len(self.shares)
        if key in ("up", "f"):
            if n:
                self.smb_cursor = (self.smb_cursor - 1) % n
        elif key in ("down", "x"):
            if n:
                self.smb_cursor = (self.smb_cursor + 1) % n
        elif key in ("enter", "4"):
            self.smb_connect()
            return
        elif key in ("esc", "5"):
            self.mode = "browse"
            return
        elif key == "6":
            self.smb_edit()
            return
        elif key == "7":
            if n:
                self.smb_ask_delete()
            else:
                self.notify("还没有连接", "error", 1.5)
            return
        elif key == "8":
            self.smb_new()
            return
        # 保证选中行可见
        if self.smb_cursor < self.smb_scroll:
            self.smb_scroll = self.smb_cursor
        if self.smb_cursor >= self.smb_scroll + ROWS:
            self.smb_scroll = self.smb_cursor - ROWS + 1

    def key_smbform(self, key):
        # 注意：这里只有 Esc 才取消。表单里的 5 必须留给打字（端口 5006 一按 5 就退出去太坑）
        if key in ("up", "f"):
            self.smb_field_step(-1)
        elif key in ("down", "x"):
            self.smb_field_step(1)
        elif key in ("left", "z", "right", "c"):
            fields = self.smb_fields()
            if fields:
                k = fields[min(self.form_field, len(fields) - 1)][0]
                if k in ("version", "https"):
                    self.smb_edit_field()
                    return
            self.smb_field_step(1 if key in ("right", "c") else -1)
        elif key in ("enter", "4"):
            self.smb_edit_field()
        elif key == "8":
            self.smb_save(connect=True)
        elif key == "7":
            self.smb_save(connect=False)
        elif key == "backspace":
            # 清空当前字段，比重进输入框全删快
            fields = self.smb_fields()
            if fields:
                k, label = fields[min(self.form_field, len(fields) - 1)]
                if k not in ("version", "https") and self.form_share is not None:
                    self.form_share[k] = 0 if k == "port" else ""
                    self.notify("已清空 " + label, "ok", 1.2)
        elif key in ("esc", "tab"):
            self.mode = "smb"
        elif len(key) == 1:
            # 直接敲字：自动进入该字段的输入框，并把首字符带进去。
            # 密码字段用宽字符集，否则 `!` `#` 这类开头根本敲不进来。
            fields = self.smb_fields()
            k = fields[min(self.form_field, len(fields) - 1)][0] if fields else ""
            ok_chars = PASSWORD_CHARS if k == "password" else INPUT_CHARS
            if key.isalnum() or key in ok_chars:
                self.smb_edit_field(prefix=key)

    def key_roots(self, key):
        n = len(self.roots)
        if key in ("up", "f"):
            if self.root_cursor == 0 and n:
                self.root_cursor = n - 1
            else:
                self.root_cursor = max(0, self.root_cursor - 1)
        elif key in ("down", "x"):
            if n and self.root_cursor >= n - 1:
                self.root_cursor = 0
            else:
                self.root_cursor = min(n - 1, self.root_cursor + 1)
        elif key in ("pageup", "z"):
            self.root_cursor = max(0, self.root_cursor - ROWS)
        elif key in ("pagedown", "c"):
            self.root_cursor = min(n - 1, self.root_cursor + ROWS)
        elif key in ("enter", "4"):
            self.switch_root(self.root_cursor)
            return
        elif key in ("esc", "5"):
            self.mode = "browse"
            return
        # 滚动跟随光标（储存位置超过一屏时）
        self.root_scroll = max(0, min(self.root_scroll, max(0, n - ROWS)))
        if self.root_cursor < self.root_scroll:
            self.root_scroll = self.root_cursor
        if self.root_cursor >= self.root_scroll + ROWS:
            self.root_scroll = self.root_cursor - ROWS + 1

    def key_confirm(self, key):
        if key in ("left", "z", "right", "c"):
            self.dialog_idx = 1 - self.dialog_idx
        elif key in ("y", "Y"):
            self.dialog_idx = len(self.dialog_buttons) - 1
            self._confirm_run()
        elif key in ("n", "N"):
            self.dialog_idx = 0
            self._confirm_run()
        elif key in ("enter", "4"):
            self._confirm_run()
        elif key in ("esc", "5"):
            self.dialog_action = None
            self.mode = "browse"

    def _confirm_run(self):
        ok = self.dialog_idx == len(self.dialog_buttons) - 1
        act = self.dialog_action
        self.dialog_action = None
        if act:
            act(ok)

    def key_input(self, key):
        if key == "esc":
            self.mode = self.input_back or "browse"
            return
        if key == "enter":
            text = self.input_text.strip()
            act = self.input_action
            self.input_action = None
            if act:
                act(text)
            else:
                self.mode = "browse"
            return
        if key == "backspace":
            self.input_text = self.input_text[:-1]
        elif key == "space":
            self.input_text += " "
        elif len(key) == 1 and (key.isalnum() or key in self.input_chars):
            self.input_text += key

    def _viewer_pan_step(self, axis):
        """放大后一次平移的归一化步长：约 16 屏幕像素。"""
        im = self.viewer_img
        if im is None:
            return 0.1
        # 与 render 等比缩放用同一套尺寸，平移范围才和裁剪范围一致
        zw, zh = Renderer.zoom_size(im.width, im.height, self.viewer_zoom)
        span = (max(0, zw - W) if axis == "x" else max(0, zh - H))
        if span <= 0:
            return 0.0
        return min(1.0, 16.0 / span)

    def _viewer_move(self, axis, delta):
        step = self._viewer_pan_step(axis)
        if not step:
            return
        attr = "viewer_pan_" + axis
        setattr(self, attr, max(0.0, min(1.0, round(getattr(self, attr) + delta * step, 4))))
        self.dirty = True

    def key_viewer(self, key):
        if key == "i":
            # 放大：以画面中心为准，最多 4 倍
            self.viewer_zoom = min(4.0, round(self.viewer_zoom + 0.5, 2))
            self.notify("放大 %.1fx · F/X/Z/C 移动" % self.viewer_zoom, "ok", 1.2)
            self.dirty = True
        elif key == "o":
            self.viewer_zoom = max(1.0, round(self.viewer_zoom - 0.5, 2))
            if self.viewer_zoom == 1.0:
                self.viewer_pan_x = self.viewer_pan_y = 0.5
            self.notify("缩小 %.1fx" % self.viewer_zoom, "ok", 1.2)
            self.dirty = True
        elif key == "6":
            # 放大状态下 6 = 复位缩放和位置（1 倍时 6 空着，不会误触）
            if self.viewer_zoom > 1.0:
                self.viewer_zoom = 1.0
                self.viewer_pan_x = self.viewer_pan_y = 0.5
                self.notify("已复位", "ok", 1.2)
                self.dirty = True
        elif self.viewer_zoom > 1.0 and key in ("left", "z"):
            self._viewer_move("x", -1)
        elif self.viewer_zoom > 1.0 and key in ("right", "c"):
            self._viewer_move("x", 1)
        elif self.viewer_zoom > 1.0 and key in ("up", "f"):
            self._viewer_move("y", -1)
        elif self.viewer_zoom > 1.0 and key in ("down", "x"):
            self._viewer_move("y", 1)
        elif key in ("left", "up", "z", "f", "4"):
            self.viewer_step(-1)
        elif key in ("right", "down", "c", "x", "5"):
            self.viewer_step(1)
        elif key in ("esc", "8"):
            self.mode = "browse"
        elif key in ("7", "enter"):
            self.viewer_download()

    def key_text(self, key):
        rows = self.text_rows()
        maxs = max(0, len(self.text_lines) - rows)
        if key in ("down", "x", "5"):
            self.text_scroll = min(maxs, self.text_scroll + 1)
        elif key in ("up", "f", "4"):
            self.text_scroll = max(0, self.text_scroll - 1)
        elif key in ("pagedown", "c", "6"):
            self.text_scroll = min(maxs, self.text_scroll + rows)
        elif key in ("pageup", "z"):
            self.text_scroll = max(0, self.text_scroll - rows)
        elif key in ("home", "7"):
            self.text_scroll = 0
        elif key in ("end", "8"):
            self.text_scroll = maxs
        elif key == "esc":
            self.mode = "browse"

    def key_audio(self, key):
        if key in ("4", "left", "z", "up", "f"):
            self.audio_step(-1)
        elif key in ("5", "right", "c", "down", "x"):
            self.audio_step(1)
        elif key == "6":
            if self.media.toggle_pause():
                self.notify("已暂停" if self.media.paused else "继续播放", "ok", 1.2)
            else:
                self.notify("暂停失败：播放器没有响应", "error", 2)
        elif key in ("7", "8"):
            self.media.stop()
            self.mode = "browse"
            self.notify("已停止播放")
        elif key == "esc":
            self.mode = "browse"
            self.notify("后台播放中 · 再按 8 可停止", "ok", 2)

    # ---------------------------------------------------------------- 循环

    def render(self):
        img = self._render()
        if self._hold_esc:
            self.R.hold_banner(img, self._hold_esc[0], self._hold_esc[1])
        return img

    def _render(self):
        m = self.mode
        if m not in ("confirm", "input"):
            self._ui_base = m
        # 弹窗要叠在底层页面上（和系统 modal 的遮罩一样），先画底层再叠
        if m in ("confirm", "input"):
            base = self._ui_base if self._ui_base not in ("confirm", "input", m) else "browse"
            saved = self.mode
            self.mode = base
            try:
                under = self._render()
            finally:
                self.mode = saved
            self.R._img = under.copy()
        if m == "menu":
            return self.R.menu(self)
        if m == "roots":
            return self.R.roots(self)
        if m == "confirm":
            return self.R.confirm(self)
        if m == "input":
            return self.R.input_box(self)
        if m == "viewer":
            return self.R.viewer(self)
        if m == "audio":
            return self.R.audio(self)
        if m == "player":
            return self.R.player_wait(self)
        if m == "text":
            return self.R.text_view(self)
        if m == "info":
            return self.R.info(self)
        if m == "progress":
            return self.R.progress(self)
        if m == "smb":
            return self.R.smb(self)
        if m == "smbtype":
            return self.R.smbtype(self)
        if m == "smbform":
            return self.R.smbform(self)
        if m == "busy":
            return self.R.busy(self)
        if m == "help":
            return self.R.help(self)
        return self.R.browser(self)

    def draw(self):
        self.disp.show(self.render())
        self.dirty = False

    def tick(self):
        """推进与时间相关的状态（消息超时、时钟、播放进度）。

        设备主循环和电脑上的模拟器（sim.py）都调它，保证行为一致。
        """
        if self.message and time.time() > self.message_until:
            self.message = ""
            self.dirty = True
        if self.jump_text and not self.message:
            self.jump_text = ""
            self.dirty = True
        now = time.strftime("%H:%M")
        if now != self._last_clock:
            self._last_clock = now
            self.dirty = True
        if self.mode == "audio":
            if not self.media.playing():
                self.audio_next_when_done()
            elif time.time() - self._last_media_tick > 0.5:
                self._last_media_tick = time.time()
                self.dirty = True
        if self.mode == "player" and self._video_proc is not None \
                and self._video_proc.poll() is not None:
            # 播放器自己播完退出了，跟随回列表
            self._video_proc = None
            self.mode = "browse"
            self.dirty = True
        self._poll_update()
        self._poll_viewer()
        # 长按 ESC 退出倒计时：按住超过 0.25s 才显示，免得轻按闪一下
        fp = getattr(self.kb, "hold_progress", None)
        prog = fp() if fp else None
        if prog and prog[0] >= 0.25:
            self._hold_esc = prog
            self.dirty = True
        elif self._hold_esc is not None:
            self._hold_esc = None
            self.dirty = True

    def run(self):
        try:
            while self.running:
                if self.dirty:
                    self.draw()
                self.tick()
                for k in self.kb.read(0.12):
                    self.handle(k)
                    self.dirty = True
        finally:
            self.stop_video()
            self.media.stop()
            self.disp.close()
            self.kb.close()
