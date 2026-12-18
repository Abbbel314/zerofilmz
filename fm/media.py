"""媒体播放：mpv（IPC 控制，能真暂停/定位/取进度）→ ffplay（计时估进度）。

播放器查找顺序：
    1. config.json 里的显式路径（mpv_path / ffplay_path / ffprobe_path）
    2. 系统 PATH（设备上 `apt install mpv` 后就是这种）
    3. 项目旁边的 tools 目录（`<项目>/tools/mpv/mpv.exe`，便携版放这里就行）

第 3 条是为了「双击就能用」：电脑上的 mpv 不一定在 PATH 里，
把便携版丢进 tools 目录即可，不用改系统环境变量。

IPC 通道：Windows 上 mpv 用命名管道（\\\\.\\pipe\\name），POSIX 用 Unix socket。
"""
import ctypes
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import time

DEVNULL = subprocess.DEVNULL

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)

_IS_NT = os.name == "nt"

if _IS_NT:
    import msvcrt
    from ctypes import wintypes
    _kernel32 = ctypes.windll.kernel32


# ---------------------------------------------------------------- 找可执行文件

def find_binary(cfg, name, cfg_key=None):
    """按「配置 → PATH → 项目 tools 目录」找可执行文件，返回绝对路径或 None。"""
    exe = name + ".exe" if _IS_NT else name

    if cfg_key:
        v = (cfg.get(cfg_key) or "").strip()
        if v:
            v = os.path.expanduser(v)
            if os.path.isfile(v):
                return v
            # 允许只写目录
            cand = os.path.join(v, exe)
            if os.path.isfile(cand):
                return cand

    w = shutil.which(name)
    if w:
        return w

    bases = []
    env_tools = os.environ.get("ZEROFILMZ_TOOLS") or os.environ.get("CPZ_TOOLS")      # 启动脚本可以显式指过来
    if env_tools:
        bases += [env_tools, os.path.join(env_tools, name)]
    bases += [
        os.path.join(_ROOT, "tools", name),            # 项目内 tools/<name>/
        os.path.join(_ROOT, "tools"),                  # 项目内 tools/
        os.path.join(_ROOT, "..", "tools", name),      # 兄弟目录
        os.path.join(_ROOT, "..", "..", "tools", name),  # 上两级（D:\CardputerZero\projects\x → D:\CardputerZero\tools）
        os.path.join(_ROOT, "bin"),
    ]
    for b in bases:
        p = os.path.join(os.path.normpath(b), exe)
        if os.path.isfile(p):
            return p
    return None


# ---------------------------------------------------------------- IPC 通道

class _Ipc:
    """mpv 的 IPC：Windows 命名管道 / POSIX Unix socket，带非阻塞读取。"""

    def __init__(self, target):
        self.target = target
        self.f = None          # 命名管道文件对象
        self.sock = None
        self._rid = 0
        self._buf = b""

    def connect(self, timeout=2.5):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if _IS_NT:
                    self.f = open(self.target, "r+b", buffering=0)
                else:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.settimeout(0.5)
                    s.connect(self.target)
                    self.sock = s
                return True
            except OSError:
                time.sleep(0.05)
        return False

    @property
    def ok(self):
        return self.f is not None or self.sock is not None

    def _write(self, data):
        if self.f is not None:
            self.f.write(data)
        else:
            self.sock.sendall(data)

    def _read(self, n):
        if self.f is not None:
            return self.f.read(n)
        return self.sock.recv(n)

    def _wait_readable(self, wait):
        """不阻塞地等数据：能读就 True。"""
        if self.f is not None:
            try:
                h = msvcrt.get_osfhandle(self.f.fileno())
                avail = wintypes.DWORD()
                if _kernel32.PeekNamedPipe(h, None, 0, None, ctypes.byref(avail), None):
                    if avail.value > 0:
                        return True
            except OSError:
                pass
            time.sleep(wait)
            return False
        try:
            r, _, _ = select.select([self.sock], [], [], wait)
            return bool(r)
        except (OSError, ValueError):
            return False

    def cmd(self, *args, timeout=2.0):
        """发一条命令，等对应的响应。超时返回 None（不会卡住调用方）。"""
        if not self.ok:
            return None
        self._rid += 1
        rid = self._rid
        try:
            self._write((json.dumps({"command": list(args), "request_id": rid}) + "\n").encode())
        except OSError:
            return None

        t0 = time.time()
        while time.time() - t0 < timeout:
            if not self._wait_readable(0.02):
                continue
            try:
                chunk = self._read(4096)
            except (OSError, ValueError):
                return None
            if not chunk:
                time.sleep(0.02)
                continue
            self._buf += chunk
            while b"\n" in self._buf:
                line, self._buf = self._buf.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if msg.get("request_id") != rid:
                    continue
                err = msg.get("error")
                if err and err != "success":
                    return None
                return msg.get("data")
        return None

    def close(self):
        for obj in (self.f, self.sock):
            if obj is not None:
                try:
                    obj.close()
                except OSError:
                    pass
        self.f = None
        self.sock = None


# ---------------------------------------------------------------- 播放器

class MediaPlayer:
    def __init__(self, cfg):
        self.cfg = cfg
        self.mpv = find_binary(cfg, "mpv", "mpv_path")
        self.ffplay = find_binary(cfg, "ffplay", "ffplay_path")
        self.ffprobe = find_binary(cfg, "ffprobe", "ffprobe_path")
        self.proc = None
        self.ipc = None
        self.pipe_path = ""
        self.path = ""
        self.duration = 0.0
        self.started = 0.0
        self.paused_at = 0.0
        self.paused_total = 0.0
        self.paused = False

    # ---------------------------------------------------------------- 能力

    @property
    def available(self):
        return bool(self.mpv or self.ffplay)

    def engine(self):
        if self.mpv:
            return "mpv"
        if self.ffplay:
            return "ffplay"
        return ""

    def supports_pause(self):
        """mpv 走 IPC 一定能暂停；ffplay 用进程挂起（SIGSTOP / NtSuspend），也能。"""
        return self.available

    # ---------------------------------------------------------------- 时长

    def probe_duration(self, path):
        if self.ffprobe:
            try:
                out = subprocess.run(
                    [self.ffprobe, "-v", "error", "-show_entries", "format=duration",
                     "-of", "csv=p=0", path],
                    stdout=subprocess.PIPE, stderr=DEVNULL, timeout=8, **_no_window())
                val = float((out.stdout or b"0").decode().strip() or 0.0)
                if val > 0:
                    return val
            except Exception:
                pass
        return 0.0

    # ---------------------------------------------------------------- 播放

    def play(self, path):
        # 已经在播（mpv + IPC 可用）就直接 loadfile 切歌：不重启进程、不重开音频设备，
        # 切歌从「秒级」降到「百毫秒级」
        if (self.mpv and self.playing() and self.ipc is not None
                and self.path and self.path != path):
            try:
                self.path = path
                self.duration = 0.0
                self.started = time.time()
                self.paused = False
                self.paused_total = 0.0
                self.ipc.cmd("loadfile", path, "replace")
                self.ipc.cmd("set_property", "pause", False)
                self._sync_duration()
                return self.playing()
            except Exception:
                pass
        self.stop()
        if not self.available:
            return False
        self.path = path
        self.duration = 0.0
        try:
            if self.mpv:
                self._start_mpv(path)          # 时长优先走 IPC，拿不到再 ffprobe
                if self.duration <= 0:
                    self.duration = self.probe_duration(path)
            else:
                self.duration = self.probe_duration(path)
                self._start_ffplay(path)
        except Exception:
            self.stop()
            return False
        self.started = time.time()
        self.paused = False
        self.paused_total = 0.0
        return self.playing()

    def _sync_duration(self, tries=25, wait=0.04):
        """切歌后用 IPC 读时长（省掉每次切歌起一个 ffprobe 子进程）。"""
        for _ in range(tries):
            if self.ipc is None or not self.playing():
                break
            d = self.ipc.cmd("get_property", "duration")
            if isinstance(d, (int, float)) and d > 0:
                self.duration = float(d)
                return
            time.sleep(wait)
        if self.duration <= 0 and self.path:
            self.duration = self.probe_duration(self.path)

    def _start_mpv(self, path):
        if _IS_NT:
            # Windows 用命名管道：\\.\pipe\name
            self.pipe_path = r"\\.\pipe\cpzfm-mpv-%d" % os.getpid()
        else:
            self.pipe_path = os.path.join(
                self.cfg.get("_run_dir") or "/tmp", "cpzfm-mpv-%d.sock" % os.getpid())
            self._unlink(self.pipe_path)

        args = audio_mpv_args(self.mpv, path, self.pipe_path,
                              mute=bool(self.cfg.get("audio_mute")))
        self.proc = subprocess.Popen(args, stdout=DEVNULL, stderr=DEVNULL, **_no_window())

        self.ipc = _Ipc(self.pipe_path)
        if not self.ipc.connect():
            self.ipc = None
            return

        # duration 可能要等 file-loaded；ffprobe 没探到时用 IPC 补
        if self.duration <= 0:
            for _ in range(15):
                d = self.ipc.cmd("get_property", "duration")
                if isinstance(d, (int, float)) and d > 0:
                    self.duration = float(d)
                    break
                if self.proc.poll() is not None:
                    break
                time.sleep(0.06)

    def _start_ffplay(self, path):
        vol = 0 if self.cfg.get("audio_mute") else int(self.cfg.get("audio_volume", 60))
        args = [self.ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet",
                "-volume", str(vol), path]
        self.proc = subprocess.Popen(args, stdout=DEVNULL, stderr=DEVNULL, **_no_window())

    # ---------------------------------------------------------------- 状态

    def playing(self):
        return self.proc is not None and self.proc.poll() is None

    def position(self):
        if not self.playing():
            return self.duration if self.duration else 0.0
        if self.ipc is not None:
            pos = self.ipc.cmd("get_property", "time-pos")
            if isinstance(pos, (int, float)):
                return max(0.0, float(pos))
        # 没有 IPC：用墙钟推算，暂停期间要冻结
        now = self.paused_at if self.paused else time.time()
        return max(0.0, now - self.started - self.paused_total)

    def progress(self):
        if self.duration <= 0:
            return 0.0
        return max(0.0, min(1.0, self.position() / self.duration))

    # ---------------------------------------------------------------- 控制

    def toggle_pause(self):
        if not self.playing():
            return False

        if self.ipc is not None:
            want = not self.paused
            if self.ipc.cmd("set_property", "pause", want) is None:
                # 有些版本 set_property 成功返回空，用读回属性确认
                got = self.ipc.cmd("get_property", "pause")
                if got is not want:
                    return False
            self.paused = want
            return True

        # ffplay：挂起/恢复进程
        try:
            if self.paused:
                _resume_process(self.proc)
                self.paused_total += time.time() - self.paused_at
                self.paused = False
            else:
                _suspend_process(self.proc)
                self.paused_at = time.time()
                self.paused = True
            return True
        except Exception:
            return False

    def seek(self, delta):
        if self.ipc is not None:
            self.ipc.cmd("seek", float(delta), "relative")
            return True
        return False

    def set_mute(self, mute):
        if self.ipc is not None:
            self.ipc.cmd("set_property", "mute", bool(mute))
            return True
        return False

    def stop(self):
        if self.ipc is not None:
            self.ipc.close()
            self.ipc = None
        if self.proc is not None:
            try:
                if self.paused:
                    _resume_process(self.proc)      # 挂起状态下先恢复再杀
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
        if self.pipe_path and not _IS_NT:
            self._unlink(self.pipe_path)
        self.pipe_path = ""
        self.paused = False
        self.path = ""
        self.duration = 0.0
        self.started = 0.0
        self.paused_total = 0.0

    @staticmethod
    def _unlink(p):
        try:
            os.unlink(p)
        except OSError:
            pass


# ---------------------------------------------------------------- 进程挂起

def _suspend_process(proc):
    if _IS_NT:
        handle = _open_proc(proc)
        try:
            if ctypes.windll.ntdll.NtSuspendProcess(handle) != 0:
                raise OSError("NtSuspendProcess failed")
        finally:
            _kernel32.CloseHandle(handle)
    else:
        os.kill(proc.pid, signal.SIGSTOP)


def _resume_process(proc):
    if _IS_NT:
        handle = _open_proc(proc)
        try:
            if ctypes.windll.ntdll.NtResumeProcess(handle) != 0:
                raise OSError("NtResumeProcess failed")
        finally:
            _kernel32.CloseHandle(handle)
    else:
        os.kill(proc.pid, signal.SIGCONT)


def _open_proc(proc):
    PROCESS_SUSPEND_RESUME = 0x0800
    h = _kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, proc.pid)
    if not h:
        raise OSError("OpenProcess failed")
    return h


# ---------------------------------------------------------------- 视频

def audio_mpv_args(mpv, path, pipe_path, mute=False):
    """后台音频播放的 mpv 参数：缓存/预读 + 关掉封面/字幕/脚本扫描（NAS 目录读得慢）。"""
    args = [mpv, "--no-video", "--no-terminal", "--really-quiet",
            "--audio-display=no", "--input-ipc-server=" + pipe_path,
            "--cache=yes", "--cache-pause-initial=no", "--cache-secs=5",
            "--demuxer-readahead-secs=5", "--demuxer-max-bytes=8MiB",
            "--cover-art-auto=no", "--sub-auto=no", "--audio-file-auto=no",
            "--load-scripts=no", "--save-position-on-quit=no"]
    if mute:
        args.append("--mute=yes")
    args.append(path)
    return args


def video_command(cfg, path, mpv=None, ffplay=None):
    """视频交给全屏播放器：mpv(drm) → mpv(fbdev) → ffplay，逐个降级。"""
    tpl = (cfg.get("player") or "").strip()
    if tpl:
        return tpl.replace("{file}", '"%s"' % path)
    mpv = mpv or find_binary(cfg, "mpv", "mpv_path")
    chain = []
    if mpv:
        # 缓存/预读：NAS（FUSE/SMB）上的大文件 mpv 会当成「本地文件」不缓存，
        # 每读一块都要等网络。开 cache 但预读别贪大（30s/32MiB 会把起播卡死），
        # 4 秒/6MiB 刚刚好；cache-pause-initial=no 保证起播不等缓冲。
        # 帧率优化（320 屏低配设备）：
        #   sws-scaler=fast-bilinear + sws-fast：高清缩到 320 宽用快算法，默认缩放器是瓶颈
        #   vd-lavc-fast + skiploopfilter=all：软解时跳过耗时环节（硬解时不影响）
        #   framedrop=decoder：解码跟不上时在解码前丢帧，保持音画同步
        base = ('"%s" --fullscreen --really-quiet --no-terminal --hwdec=auto '
                '--cache=yes --cache-pause-initial=no --demuxer-readahead-secs=4 '
                '--cache-secs=4 --demuxer-max-bytes=6MiB --demuxer-max-back-bytes=1MiB '
                '--sws-scaler=fast-bilinear --sws-fast=yes '
                '--vd-lavc-fast --vd-lavc-skiploopfilter=all --framedrop=decoder '
                '--load-scripts=no --cover-art-auto=no '
                '--save-position-on-quit=no --audio-device=alsa' % mpv)
        chain.append(base + ' --vo=drm "%s"' % path)
        # 很多 SPI 小屏只有 fbtft 的 /dev/fb0、没有 /dev/dri，第一档必然失败。
        # 降级这一档也必须带 --hwdec=auto，否则等于用 CPU 软解（1080p 会掉帧）。
        chain.append(base + ' --vo=fbdev "%s"' % path)
    ffplay = ffplay or find_binary(cfg, "ffplay", "ffplay_path")
    if ffplay:
        chain.append('"%s" -fs -autoexit -framedrop -loglevel quiet "%s"' % (ffplay, path))
    return " || ".join(chain)


def _no_window():
    if _IS_NT:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        return {"startupinfo": si, "creationflags": 0x08000000}
    return {}
