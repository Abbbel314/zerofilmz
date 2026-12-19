#!/usr/bin/env python3
"""无设备冒烟测试：在电脑上把整条交互链路跑一遍，任何异常直接抛出。

    python smoke.py

会覆盖：进入目录 / 返回上级 / 排序 / 菜单 / 重命名 / 新建文件夹 / 删除确认 /
预览图片 / 打开文本 / 下载 / 切换存储位置 / 帮助，逐帧渲染。
"""
import io
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from PIL import Image

from fm import app as appmod
from fm import config as cfgmod
from fm import display, keys, media, render

DEMO = os.path.join(HERE, ".demo")


def build(cfg):
    R = render.Renderer(cfg)
    a = appmod.App(cfg, R, display.NullDisplay(), keys.ScriptedReader([]))
    return a


def frames(a, keys_seq):
    out = []
    for k in keys_seq:
        a.handle(k)
        out.append(a.render())
    return out


def wait_viewer(a, timeout=6.0):
    """等后台图片解码完成（tick 收结果），返回是否成功。"""
    end = time.time() + timeout
    while time.time() < end:
        a.tick()
        if a.viewer_img is not None:
            return True
        if a.viewer_status and a.viewer_status != "加载中…":
            return False
        time.sleep(0.01)
    return False


def main():
    if not os.path.isdir(os.path.join(DEMO, "nas", "video")):
        import preview
        preview.make_demo()
        preview.make_cfg()

    # 在临时副本上折腾，别污染 .demo
    work = tempfile.mkdtemp(prefix="cpzfm-")
    src = os.path.join(DEMO, "nas")
    dst = os.path.join(work, "nas")
    shutil.copytree(src, dst)

    cfg = cfgmod.load()
    cfg["_fixed_time"] = "20:41"
    cfg["roots"] = [
        {"name": "视频", "path": os.path.join(dst, "video")},
        {"name": "照片", "path": os.path.join(dst, "pictures")},
        {"name": "本机", "path": work},
    ]
    cfg["download_dir"] = os.path.join(work, "Download")

    a = build(cfg)
    assert a.mode == "browse" and a.entries, "首屏没有内容"

    # 长按 ESC 2 秒退出（任何页面都生效；按住时有倒计时提示）
    from fm import keys as keysmod
    assert keysmod.HOLD_KEYS["esc"] == 2.0, "长按退出应改为 2 秒"
    a._hold_esc = (0.6, 2.0)
    assert a.render().size == (320, 170)
    a._hold_esc = None
    a.handle("esc_hold")
    assert not a.running, "长按 ESC 应该退出"
    a.running = True

    # 菜单里的「回到主页」按钮：切回第一个存储位置（设备上 = /home/abbbel）
    a.switch_root(1)
    a.open_menu()
    assert a.menu_items[0][0] == "回到主页", "菜单第一项应该是回到主页"
    a.menu_idx = 0
    a.handle("enter")
    assert a.mode == "browse" and a.root_idx == 0, "菜单回主页失败"

    for img in frames(a, ["down", "down", "up", "enter", "esc", "esc"]):
        assert img.size == (320, 170)

    # 回绕：光标在第一个项目时按 F（上）→ 直接跳到最后一项
    a.switch_root(0)
    assert len(a.entries) > 1, "需要至少两项来测回绕"
    a.cursor = 0
    a.handle("f")
    assert a.cursor == len(a.entries) - 1, "文件列表首项按 F 应跳到最底部，实际 %d" % a.cursor
    assert a.scroll == max(0, len(a.entries) - 5), "跳到底后滚动位置没跟上：%d" % a.scroll
    a.handle("f")
    assert a.cursor == len(a.entries) - 2, "非首项按 F 应只上移一格"
    a.cursor = 0
    a.open_menu()
    a.menu_idx = 0
    a.handle("f")
    assert a.menu_idx == len(a.menu_items) - 1, "菜单首项按 F 应跳到最底部"
    assert a.menu_scroll + 5 > a.menu_idx, "菜单跳到底后滚动没跟上"
    # 末项按 X → 回到第一项（列表 + 菜单）
    a.handle("esc")
    a.cursor = len(a.entries) - 1
    a.handle("x")
    assert a.cursor == 0, "文件列表末项按 X 应回到第一项"
    a.open_menu()
    n = len(a.menu_items)
    a.menu_idx = n - 1
    a.menu_scroll = max(0, n - 5)
    a.handle("x")
    assert a.menu_idx == 0 and a.menu_scroll == 0, "菜单末项按 X 应回到第一项"
    # 菜单 Z/C 整页翻页
    a.handle("c")
    assert a.menu_scroll == 5 and a.menu_idx >= 5, "菜单 C 应整页下翻"
    a.handle("z")
    assert a.menu_scroll == 0 and a.menu_idx == 0, "菜单 Z 应整页上翻"
    # 空格 = 返回
    a.handle("space")
    assert a.mode == "browse", "空格在菜单应返回"
    a.handle("space")
    assert a.mode == "roots", "浏览界面空格应返回上一级（根目录打开存储位置）"
    a.handle("space")
    assert a.mode == "browse", "存储位置界面空格应返回"

    # 存储位置：不存在的目录被过滤、光标下移时列表跟随滚动
    cfg2 = dict(cfg)
    cfg2["roots"] = [{"name": "不存在", "path": os.path.join(work, "no-such-dir")},
                     {"name": "本机", "path": work}]
    a2 = build(cfg2)
    assert [r["name"] for r in a2.roots] == ["本机"], "不存在的存储位置应被过滤"
    saved_roots, saved_idx = a.roots, a.root_idx
    a.roots = [{"name": "r%d" % i, "path": work} for i in range(9)]
    a.root_idx = 0
    a.root_scroll = 0
    a.open_roots()
    for _ in range(7):
        a.handle("x")
    assert a.root_cursor == 7, a.root_cursor
    assert a.root_scroll == 3, "存储位置下移时光标不可见，scroll=%d" % a.root_scroll
    a.render()
    a.handle("x")
    assert a.root_cursor == 8 and a.root_scroll == 4
    a.handle("x")
    assert a.root_cursor == 0 and a.root_scroll == 0, "存储位置末项按 X 应回绕到第一项"
    a.roots, a.root_idx = saved_roots, saved_idx
    a.root_scroll = 0
    a.mode = "browse"
    a.reload()

    # 排序
    a.cycle_sort(); a.cycle_sort(); a.cycle_sort()
    assert a.sort_mode == "name"

    # 预览第一张图（后台解码，tick 收结果；缩略图不超过屏幕尺寸）
    a.switch_root(1)
    a.enter_dir(os.path.join(DEMO, "nas", "pictures", "2024 胶片", "徕卡M6"))
    a.cursor = 0
    a.open_current()
    assert a.mode == "viewer", a.mode
    assert wait_viewer(a), "图片没加载出来：" + a.viewer_status
    assert a.viewer_img.size[0] <= render.W and a.viewer_img.size[1] <= render.H, \
        "预览图没有按屏幕尺寸降采样：%s" % (a.viewer_img.size,)
    a.handle("right")
    assert wait_viewer(a), "翻到下一张没加载出来"
    a.handle("left")
    assert wait_viewer(a), "翻回上一张没加载出来"
    # i / o 放大缩小：0.5 一档、1~4 倍，翻页自动复位
    assert a.viewer_zoom == 1.0
    for _ in range(3):
        a.handle("i")
    assert a.viewer_zoom == 2.5, a.viewer_zoom
    a.render()                          # 放大渲染不崩
    # 等比例缩放：宽高同乘倍率，不能把短边拉满屏幕造成变形（4:3 照片曾横向拉伸）
    tw, th = a.viewer_img.size
    for z in (1.2, 1.5, 2.5, 4.0):
        zw, zh = render.Renderer.zoom_size(tw, th, z)
        assert abs((zw / zh) - (tw / th)) < 0.02, \
            "缩放必须等比：%sx%s @%.1f -> %sx%s" % (tw, th, z, zw, zh)
    a.render()                          # 等比放大渲染不崩
    # 放大后平移：F/X/Z/C 和方向键移动位置，边界钳在 0..1
    assert a.viewer_pan_x == 0.5 and a.viewer_pan_y == 0.5
    a.handle("z")
    px_after_left = a.viewer_pan_x
    assert px_after_left < 0.5, "放大后 Z 应左移画面：%s" % a.viewer_pan_x
    a.handle("left")
    assert a.viewer_pan_x < px_after_left, "left 也应左移画面"
    a.handle("f")
    assert a.viewer_pan_y < 0.5, "放大后 F 应上移画面"
    a.handle("c"); a.handle("c")
    assert a.viewer_pan_x > px_after_left, "C 应右移画面"
    a.handle("x")
    assert a.viewer_pan_y > 0.0, "X 应下移画面"
    for _ in range(50):
        a.handle("right")
    assert a.viewer_pan_x == 1.0, "平移应钳在边界：%s" % a.viewer_pan_x
    a.render()                          # 平移到边界渲染不崩
    a.handle("6")
    assert a.viewer_zoom == 1.0 and a.viewer_pan_x == 0.5 and a.viewer_pan_y == 0.5, \
        "6 应复位缩放和位置"
    for _ in range(10):
        a.handle("i")
    assert a.viewer_zoom == 4.0, "放大应有上限"
    for _ in range(10):
        a.handle("o")
    assert a.viewer_zoom == 1.0, "缩小应到 1.0 停住"
    a.handle("i")
    a.handle("z")                       # 移动后再按 5 翻页，倍率和位置都要复位
    a.handle("5")
    assert wait_viewer(a) and a.viewer_zoom == 1.0 and a.viewer_pan_x == 0.5, \
        "翻页应复位放大和平移"
    a.render()
    a.handle("esc")

    # 文本
    a.enter_dir(os.path.join(DEMO, "nas", "pictures", "2024 胶片"))
    for i, e in enumerate(a.entries):
        if e.kind == "text":
            a.cursor = i
            break
    a.open_current()
    assert a.mode == "text", a.mode
    frames(a, ["down", "down", "pagedown", "end", "home", "esc"])

    # 菜单 + 重命名 + 新建 + 删除确认
    a.switch_root(0)
    a.open_menu()
    a.render()
    a.handle("esc")
    a.cursor = 0
    name = a.current().name
    a.ask_input("重命名", name, lambda v: a.do_rename(v + "_x"))
    a.handle("backspace"); a.handle("enter")
    renamed = [e.name for e in a.entries if e.name.endswith("_x")]
    assert renamed, "重命名失败"
    a.do_rename(name)
    assert os.path.exists(os.path.join(a.path, name)), "重命名没有还原"

    a.ask_input("新建文件夹", "smoke-test", lambda v: a.do_mkdir(v))
    a.handle("enter")
    assert os.path.isdir(os.path.join(a.path, "smoke-test"))
    for i, e in enumerate(a.entries):
        if e.name == "smoke-test":
            a.cursor = i
            break
    a.ask("删除确认", ["x"], ["取消", "删除"], lambda ok: a.do_delete() if ok else None)
    a.dialog_idx = 1
    a.handle("enter")
    assert not os.path.exists(os.path.join(a.path, "smoke-test")), "删除失败"

    # 复制 / 剪切 / 粘贴（本机两个目录之间）
    src_dir = os.path.join(work, "cb-src")
    dst_dir = os.path.join(work, "cb-dst")
    os.makedirs(os.path.join(src_dir, "folder", "deep"), exist_ok=True)
    os.makedirs(dst_dir, exist_ok=True)
    with open(os.path.join(src_dir, "hello.txt"), "w", encoding="utf-8") as f:
        f.write("clipboard-test")
    with open(os.path.join(src_dir, "folder", "deep", "nest.txt"), "w") as f:
        f.write("nested")
    # 复制单个文件
    a.enter_dir(src_dir)
    for i, e in enumerate(a.entries):
        if e.name == "hello.txt":
            a.cursor = i
            break
    a.clipboard_set(cut=False)
    assert a.clipboard and a.clipboard["name"] == "hello.txt", "复制没记进剪贴板"
    a.enter_dir(dst_dir)
    a.do_paste()
    assert os.path.isfile(os.path.join(dst_dir, "hello.txt")), "文件粘贴失败"
    assert a.clipboard is not None, "复制后剪贴板应保留（可多次粘贴）"
    # 复制目录树
    a.enter_dir(src_dir)
    for i, e in enumerate(a.entries):
        if e.name == "folder":
            a.cursor = i
            break
    a.clipboard_set(cut=False)
    a.enter_dir(dst_dir)
    a.do_paste()
    assert os.path.isfile(os.path.join(dst_dir, "folder", "deep", "nest.txt")), "目录树复制失败"
    # 剪切（目录）：粘贴后源应消失、剪贴板清空
    a.enter_dir(src_dir)
    for i, e in enumerate(a.entries):
        if e.name == "folder":
            a.cursor = i
            break
    a.clipboard_set(cut=True)
    a.enter_dir(dst_dir)
    a.do_paste()
    assert not os.path.exists(os.path.join(src_dir, "folder")), "剪切后源没删"
    assert os.path.isfile(os.path.join(dst_dir, "folder (1)", "deep", "nest.txt")), "剪切粘贴失败"
    assert a.clipboard is None, "剪切粘贴后应清空剪贴板"
    # 防自嵌套：把目标目录粘进自己里面要被拒绝
    a.enter_dir(src_dir)
    a.clipboard = {"path": src_dir, "name": "cb-src", "cut": False}
    a.enter_dir(src_dir)
    os.makedirs(os.path.join(src_dir, "cb-src"), exist_ok=True)
    a.do_paste()
    assert a.message and "粘进文件夹自己" in a.message, "目录自嵌套没有被拒绝"
    shutil.rmtree(os.path.join(src_dir, "cb-src"), ignore_errors=True)

    # .deb 回车 / 4 直接弹安装确认（不真装，验证入口）
    deb_dir = os.path.join(work, "cb-deb")
    os.makedirs(deb_dir, exist_ok=True)
    with open(os.path.join(deb_dir, "fake-app_1.0_arm64.deb"), "wb") as f:
        f.write(b"not-a-real-deb-but-enough-for-entry-test")
    a.enter_dir(deb_dir)
    a.cursor = 0
    for key in ("enter", "4", "right"):
        a.handle(key)
        assert a.mode == "confirm" and a.dialog_title == "安装到本机", \
            "%s 打开 .deb 没有弹安装确认，实际 %s / %s" % (key, a.mode, a.dialog_title)
        # 取消按钮（默认选中第 0 项）应回到列表
        a.handle("enter")
        assert a.mode == "browse", "%s 弹窗后取消没回到列表" % key

    # 下载
    for i, e in enumerate(a.entries):
        if e.kind == "video":
            a.cursor = i
            break
    a.download()
    assert os.path.isdir(cfg["download_dir"])

    # 音频播放（没有播放器时应该优雅退回列表）
    wav_dir = os.path.join(work, "audio")
    os.makedirs(wav_dir, exist_ok=True)
    import struct
    import wave
    for i in range(2):
        with wave.open(os.path.join(wav_dir, "tone%d.wav" % i), "w") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            for n in range(8000 * 4):        # 4 秒，留足时间测暂停
                w.writeframes(struct.pack("<h", int(2000 * __import__("math").sin(n / 8.0))))
    cfg["audio_mute"] = True
    a.cfg["audio_mute"] = True
    a.enter_dir(wav_dir)
    a.cursor = 0
    a.open_current()
    if a.media.available:
        assert a.mode == "audio", "应该进入音频界面，实际 " + a.mode
        a.render()

        # 暂停：按 6 之后播放位置必须冻住
        a.handle("6")
        assert a.media.paused, "按 6 之后没有进入暂停状态"
        p1 = a.media.position()
        time.sleep(0.9)
        p2 = a.media.position()
        assert abs(p2 - p1) < 0.3, "暂停后进度还在走：%.2f -> %.2f" % (p1, p2)
        a.render()                        # 暂停徽标

        # 继续：位置要重新前进
        a.handle("6")
        assert not a.media.paused, "再按 6 应该恢复播放"
        time.sleep(0.8)
        assert a.media.position() > p2 + 0.3, "恢复后进度没有前进"

        a.handle("5")          # 下一首
        assert a.mode == "audio"
        a.handle("esc")        # 回列表，后台继续
        assert a.mode == "browse"
        assert a.media.playing(), "返回列表后应该继续播"
        a.handle("8")          # 菜单里应该有「正在播放」（第 2 项，第 1 项是回主页）
        assert a.menu_items[1][0] == "正在播放"
        a.menu_idx = 1
        a.handle("enter")
        assert a.mode == "audio"
        a.handle("8")          # 停止
        assert not a.media.playing()
    else:
        assert a.mode == "browse", "没播放器时应该回到列表"

    # 视频：没有播放器时走信息卡，不崩；有播放器时非阻塞启动（等下测退出）
    a.play_video(os.path.join(wav_dir, "tone0.wav"))
    assert a.mode in ("browse", "info", "player"), a.mode
    a.stop_video()
    a.mode = "browse"

    # 视频非阻塞启动 + Esc 能退出（原实现 subprocess.call 阻塞主循环，Esc 根本读不到）
    old_cmd, old_popen = media.video_command, appmod.subprocess.Popen

    class _FakeVideoProc:
        def __init__(self):
            self.polled = None
            self.terminated = False

        def poll(self):
            return self.polled

        def wait(self, timeout=None):
            self.polled = 0
            return 0

        def terminate(self):
            self.terminated = True
            self.polled = 0

        def kill(self):
            self.terminated = True
            self.polled = 0

    fake_proc = _FakeVideoProc()
    media.video_command = lambda *args, **kw: "fakeplayer /x/movie.mp4"
    appmod.subprocess.Popen = lambda *args, **kw: fake_proc
    try:
        a.mode = "browse"
        a.play_video("/x/movie.mp4")
        assert a.mode == "player" and a._video_proc is fake_proc, \
            "视频应非阻塞启动并进入 player 模式：%s" % a.mode
        a.render()
        a.handle("esc")                 # 短按 Esc 退出播放器
        assert a.mode == "browse" and a._video_proc is None, "Esc 没能退出视频"
        # 播放器自己播完时 tick 自动回列表
        fake_proc2 = _FakeVideoProc()
        appmod.subprocess.Popen = lambda *args, **kw: fake_proc2
        a.play_video("/x/movie.mp4")
        assert a.mode == "player"
        fake_proc2.polled = 0
        a.tick()
        assert a.mode == "browse" and a._video_proc is None, "播放器结束后应自动回列表"
    finally:
        media.video_command, appmod.subprocess.Popen = old_cmd, old_popen
        a._video_proc = None
        a.mode = "browse"

    # 视频命令要带缓存/预读/丢帧参数（NAS 上大文件不卡）
    vcmd = media.video_command({"player": ""}, "/x/movie.mp4",
                               mpv="/usr/bin/mpv", ffplay="/usr/bin/ffplay")
    for flag in ("--cache=yes", "--cache-pause-initial=no", "--framedrop=decoder",
                 "-autoexit -framedrop", "--demuxer-readahead-secs=4", "--cache-secs=4",
                 "--vd-lavc-skiploopfilter=all", "--vd-lavc-fast",
                 "--sws-scaler=fast-bilinear", "--sws-fast=yes"):
        assert flag in vcmd, "视频命令缺少 %s" % flag
    assert "readahead-secs=30" not in vcmd, "预读别贪大（30 秒会把起播卡死）"
    assert vcmd.count("--vo=drm") == 1 and vcmd.count("--vo=fbdev") == 1

    # 音频播放参数：缓存/预读 + 关封面/字幕扫描
    aargs = media.audio_mpv_args("/usr/bin/mpv", "/x/song.flac", "/tmp/p.sock")
    for flag in ("--no-video", "--cache=yes", "--cover-art-auto=no",
                 "--sub-auto=no", "--audio-file-auto=no", "--cache-secs=5"):
        assert flag in aargs, "音频参数缺少 %s" % flag
    assert aargs[-1] == "/x/song.flac" and "--mute=yes" not in aargs
    assert "--mute=yes" in media.audio_mpv_args("/usr/bin/mpv", "/x/a.mp3", "/tmp/p.sock", mute=True)

    # 切歌复用同一个 mpv 进程（IPC loadfile），不重启、不重新起 ffprobe
    class _FakeProc:
        def poll(self):
            return None

    class _FakeIpc:
        def __init__(self):
            self.cmds = []

        def cmd(self, *args, **kw):
            self.cmds.append(args)
            if args[0] == "get_property" and args[1] == "duration":
                return 123.0
            return None

    mp = media.MediaPlayer({"player": ""})
    mp.mpv = "/usr/bin/mpv"
    mp.path = "/x/one.flac"
    mp.proc = _FakeProc()
    mp.ipc = _FakeIpc()
    assert mp.play("/x/two.flac"), "IPC 切歌应成功"
    assert any(c[0] == "loadfile" and c[1] == "/x/two.flac" for c in mp.ipc.cmds), \
        "切歌没走 IPC loadfile：%s" % (mp.ipc.cmds,)
    assert mp.duration == 123.0 and mp.path == "/x/two.flac", (mp.duration, mp.path)

    # SMB 连接管理（挂载动作打桩，只验证配置与界面流转）
    import fm.smb as smbmod
    old_conf, old_file = smbmod.CONF_DIR, smbmod.SHARES_FILE
    smbmod.CONF_DIR = os.path.join(work, "smbconf")
    smbmod.SHARES_FILE = os.path.join(smbmod.CONF_DIR, "shares.json")
    old_mount, old_umount, old_mounted = smbmod.mount, smbmod.umount, smbmod.is_mounted

    state = {"mounted": False}
    smbmod.mount = lambda sh, timeout=30: (state.update(mounted=True) or (True, "已连接"))
    smbmod.umount = lambda sh, timeout=20: (state.update(mounted=False) or (True, "已断开"))
    smbmod.is_mounted = lambda p: state["mounted"]

    smb_root = os.path.join(work, "nas", "testshare")
    os.makedirs(smb_root, exist_ok=True)
    with open(os.path.join(smb_root, "hello.txt"), "w", encoding="utf-8") as f:
        f.write("smb ok\n")

    # 四种协议的表单校验
    M = lambda **kw: dict({"type": "smb", "host": "h", "path": "p", "user": "u"}, **kw)
    assert smbmod.validate(M(host="")), "空地址应报错"
    assert smbmod.validate(M(host="a b")), "地址含空格应报错"
    assert smbmod.validate(M(path="")), "SMB 空共享名应报错"
    assert smbmod.validate(M(user="")), "SMB 空用户应报错"
    assert smbmod.validate(M(host="nas.local", path="My Files", user="a_b-c")) == "", \
        "合法 SMB 应通过"

    # NFS：路径必须以 / 开头，不需要用户名
    assert smbmod.validate(M(type="nfs", path="volume1/video", user="")), "NFS 相对路径应报错"
    assert smbmod.validate(M(type="nfs", path="/volume1/video", user="")) == "", \
        "NFS 绝对路径且无账号应通过"
    assert smbmod.validate(M(type="nfs", path="/v", version="5")), "NFS 版本只能是 3/4"

    # FTP / 群晖：端口范围
    assert smbmod.validate(M(type="ftp", port=99999)), "端口越界应报错"
    assert smbmod.validate(M(type="ftp", port=21)) == "", "FTP 合法端口应通过"
    assert smbmod.validate(M(type="syno", port=5006, user="abb")) == "", "群晖应通过"

    # 字段列表按类型不同
    assert len(smbmod.fields_of("smb")) == 5
    assert len(smbmod.fields_of("nfs")) == 4
    assert len(smbmod.fields_of("ftp")) == 6
    assert len(smbmod.fields_of("syno")) == 7

    a.open_smb()
    assert a.mode == "smb", "菜单进网络共享应为 smb 模式"
    a.render()
    a.handle("8")                       # 新建 → 先选协议
    assert a.mode == "smbtype", "按 8 应先选协议类型"
    assert smbmod.TYPE_ORDER[a.type_cursor] == "smb"
    a.handle("4")                       # 选 SMB
    assert a.mode == "smbform", "选类型后应进表单"
    assert len(a.form_share) and a.form_share["type"] == "smb"

    # 新建时光标默认落在「地址」上（名称可留空，别让人卡在第一行）
    assert a.smb_fields()[a.form_field][0] == "host", "新建表单应默认聚焦地址"

    # 表单里直接敲字就该进输入框（以前只有 Enter/4/6 有反应，打字完全没反馈）
    a.handle("1")
    assert a.mode == "input", "表单里敲字符应直接进输入框"
    assert a.input_text == "1", "首字符没带进输入框"
    a.input_text = ""
    # 输入框必须能敲 / : @ —— NFS 导出路径必须 / 开头，群晖账号常带 @
    for ch in "/volume1/video":
        a.handle(ch)
    assert a.input_text == "/volume1/video", "路径里的 / 敲不进去，NFS 根本没法建"
    a.input_text = ""
    a.handle("esc")
    assert a.mode == "smbform"
    a.handle("backspace")                # 清空当前字段
    assert a.form_share["host"] == ""

    a.form_share.update({"host": "192.168.1.9", "path": "video", "user": "tester",
                         "password": "secret", "mountpoint": smb_root})
    a.render()
    a.handle("8")                       # 保存并连接
    assert state["mounted"], "保存后应该发起连接"
    assert a.mode == "browse", "连上后应跳到该目录，实际 " + a.mode

    import json
    saved = json.load(open(smbmod.SHARES_FILE, encoding="utf-8"))
    assert len(saved) == 1 and saved[0]["host"] == "192.168.1.9", "配置没落盘"
    assert saved[0]["password"] == "secret", "密码没存下来"

    # 已挂载的连接要出现在「存储位置」里
    a.sync_smb_roots()
    assert any(r.get("_smb") for r in a.roots), "挂载后应并入存储位置"
    a.open_roots()
    a.render()
    a.handle("esc")

    # 编辑 → 取消，不改动
    a.open_smb()
    assert len(a.shares) == 1
    a.handle("6")
    assert a.mode == "smbform"
    a.handle("esc")
    assert a.mode == "smb"

    # 其它协议：只保存不连接，验证类型与字段落盘
    for kind, data in [
        ("nfs", {"name": "NFS 视频", "host": "192.168.1.9", "path": "/volume1/video"}),
        ("syno", {"name": "群晖", "host": "syno.local", "path": "home",
                  "user": "abb", "password": "pw", "port": 5006}),
    ]:
        a.open_smb()
        a.handle("8")
        idx = smbmod.TYPE_ORDER.index(kind)
        for _ in range(idx):
            a.handle("x")
        a.handle("4")
        assert a.mode == "smbform" and a.form_share["type"] == kind, "没进 " + kind + " 表单"
        a.form_share.update(data)
        a.render()
        a.handle("7")                    # 只保存
        assert a.mode == "smb", kind + " 保存后应回列表"
        assert any(x["type"] == kind for x in a.shares), kind + " 没落盘"

    saved = json.load(open(smbmod.SHARES_FILE, encoding="utf-8"))
    kinds = sorted(x["type"] for x in saved)
    assert "nfs" in kinds and "syno" in kinds, "多协议配置没写进文件"
    nfs_entry = [x for x in saved if x["type"] == "nfs"][0]
    assert nfs_entry["path"] == "/volume1/video", "NFS 路径写错"
    assert smbmod.mountpoint_of(nfs_entry).endswith(os.path.join("nas", "NFS 视频")), \
        "NFS 挂载点应按名称生成"

    # 清掉刚加的两条，避免影响后面的删除断言
    for kind in ("nfs", "syno"):
        while any(x["type"] == kind for x in a.shares):
            i = [x["type"] for x in a.shares].index(kind)
            a.shares.pop(i)
    smbmod.save_shares(a.shares)
    a.smb_cursor = 0

    # 删除（确认框按右键选「删除」）
    a.handle("7")
    assert a.mode == "confirm", "删除应先确认"
    a.handle("right")
    a.handle("enter")
    assert a.mode == "smb"
    assert len(a.shares) == 0, "删除后列表应为空"
    assert not state["mounted"], "删除时应断开"

    smbmod.mount, smbmod.umount, smbmod.is_mounted = old_mount, old_umount, old_mounted
    smbmod.CONF_DIR, smbmod.SHARES_FILE = old_conf, old_file
    a.shares = []
    a.mode = "browse"

    # 存储位置 / 帮助 / 空目录
    a.open_roots(); a.handle("down"); a.handle("enter")
    assert a.root_idx == 1
    a.mode = "help"; a.render()
    a.mode = "browse"

    # 在线更新（全 mock，不发真网络请求）
    from fm import updater as updmod, version as vermod
    old_check, old_dl, old_install = updmod.check, updmod.download, a._install_local_deb
    try:
        fake_info = {"version": "9.9.9", "tag": "v9.9.9", "url": "https://x/zerofilmz_9.9.9_arm64.deb",
                     "size": 123456, "notes": []}
        updmod.check = lambda cur: fake_info
        fake_deb = os.path.join(work, "zerofilmz_9.9.9_arm64.deb")
        with open(fake_deb, "wb") as f:
            f.write(b"fake")
        updmod.download = lambda url, dest, on_progress=None, should_cancel=None: (on_progress(1.0) if on_progress else None) or fake_deb
        installed = []
        a._install_local_deb = lambda p: (installed.append(p), (True, "zerofilmz 9.9.9"))[1]
        vermod.APP_VERSION = "0.2.8"

        def wait_job():
            for _ in range(100):
                if a._update_job and a._update_job.get("state") == "done":
                    return
                time.sleep(0.02)
            raise AssertionError("更新线程没结束")

        a.check_update()
        wait_job(); a.tick()
        assert a.mode == "confirm" and a.dialog_title == "发现新版本", \
            "检查更新没弹新版本确认：%s %s" % (a.mode, a.dialog_title)
        frames(a, ["down", "down"])         # 渲染确认页
        # 按 n = 取消更新
        a.handle("n")
        assert a.mode == "browse" and not installed, "按 n 应取消更新"
        a.check_update(); wait_job(); a.tick()
        assert a.mode == "confirm"
        # 按 y = 确认更新
        a.handle("y")
        wait_job(); a.tick()
        assert installed and installed[0] == fake_deb, "确认后没走安装链路"
        assert a.mode == "browse", a.mode
        assert "已更新到" in a.message, a.message

        # 已是最新版时不弹窗
        updmod.check = lambda cur: None
        a.check_update(); wait_job(); a.tick()
        assert a.mode == "browse" and "已是最新" in a.message, a.message

        # Esc 取消下载
        import threading as _thr
        updmod.check = lambda cur: fake_info

        def slow_dl(url, dest, on_progress=None, should_cancel=None):
            while True:
                if should_cancel and should_cancel():
                    raise updmod.Cancelled()
                time.sleep(0.02)

        updmod.download = slow_dl
        installed.clear()
        a.check_update(); wait_job(); a.tick()
        assert a.mode == "confirm"
        a.handle("y")
        assert a.mode == "progress", a.mode
        time.sleep(0.05)
        a.handle("esc")
        assert a.mode == "browse" and a._update_job is None, "Esc 应取消下载"
        assert "已取消" in a.message, a.message
        time.sleep(0.15)
        assert not installed, "取消后不应走安装"

        # Esc 取消检查
        def slow_check(cur):
            time.sleep(0.3)
            return fake_info

        updmod.check = slow_check
        a.check_update()
        assert a.mode == "busy", a.mode
        a.handle("esc")
        assert a.mode == "browse" and a._update_job is None, "Esc 应取消检查"
        time.sleep(0.4)
        a.tick()
        assert a.mode == "browse", "取消检查后不应再弹确认框"
    finally:
        updmod.check, updmod.download = old_check, old_dl
        a._install_local_deb = old_install

    # 图片预览加速：大图降采样 + 缩略图磁盘缓存
    from fm import imaging as imgmod
    old_cache_dir = imgmod.CACHE_DIR
    try:
        imgmod.CACHE_DIR = os.path.join(work, "thumbs")
        big = os.path.join(work, "big-photo.jpg")
        Image.new("RGB", (2400, 1800), (180, 90, 40)).save(big, quality=92)
        im1 = imgmod.load_thumb(big, (render.W, render.H))
        assert im1.size[0] <= render.W and im1.size[1] <= render.H, im1.size
        cached = [n for n in os.listdir(imgmod.CACHE_DIR) if n.endswith(".jpg")]
        assert cached, "缩略图没写缓存"
        im2 = imgmod.load_thumb(big, (render.W, render.H))
        assert im2.size == im1.size, "缓存读回来的尺寸不一致"

        # WebP：Pillow 支持时直接解；不支持时走 ffmpeg / dwebp 兜底
        webp = os.path.join(work, "pic.webp")
        Image.new("RGB", (1200, 900), (90, 160, 210)).save(webp, "WEBP", quality=80)
        imw = imgmod.load_thumb(webp, (render.W, render.H))
        assert imw.size[0] <= render.W and imw.size[1] <= render.H, imw.size
        if shutil.which("ffmpeg") or shutil.which("dwebp"):
            ext = imgmod._external_decode(webp, (render.W, render.H))
            assert ext is not None and ext.size[0] <= render.W, "WebP 外部解码兜底失败"

        # EXIF 内嵌缩略图：先垫低清预览（只读文件头），后台再出清晰版
        import struct as _st

        def _make_exif_with_thumb(thumb_bytes):
            ifd0 = 8
            ifd1 = ifd0 + 6
            toff = ifd1 + 30
            out = bytearray()
            out += b"II*\x00" + _st.pack("<I", ifd0)
            out += _st.pack("<H", 0) + _st.pack("<I", ifd1)
            out += _st.pack("<H", 2)
            out += _st.pack("<HHII", 0x0201, 4, 1, toff)
            out += _st.pack("<HHII", 0x0202, 4, 1, len(thumb_bytes))
            out += _st.pack("<I", 0)
            out += thumb_bytes
            return bytes(out)

        with_thumb = os.path.join(work, "with-thumb.jpg")
        Image.new("RGB", (1800, 1400), (60, 140, 90)).save(with_thumb, quality=90)
        tb = io.BytesIO()
        Image.new("RGB", (160, 120), (220, 60, 50)).save(tb, "JPEG", quality=85)
        payload = b"Exif\x00\x00" + _make_exif_with_thumb(tb.getvalue())
        seg = b"\xff\xe1" + _st.pack(">H", len(payload) + 2) + payload
        with open(with_thumb, "rb") as f:
            raw_jpg = f.read()
        with open(with_thumb, "wb") as f:
            f.write(raw_jpg[:2] + seg + raw_jpg[2:])
        pv = imgmod.exif_thumb(with_thumb, (render.W, render.H))
        assert pv is not None and pv.size == (160, 120), pv and pv.size
        # 预览阶段：任务还没 done 也先把低清图亮出来
        jprev = Image.new("RGB", (160, 120), (1, 2, 3))
        a._viewer_job = {"token": a._viewer_token, "img": None, "preview": jprev,
                         "err": None, "done": False}
        a.viewer_img = None
        a._poll_viewer()
        assert a.viewer_img is jprev, "低清预览没有先亮屏"
        a._viewer_job = None
        a.viewer_img = None
        a.viewer_status = ""

        # 群晖挂载点里的照片：走服务器缩略图接口（mock 掉网络），并落本地缓存
        import fm.synodsm as synomod
        old_shares = smbmod.SHARES_FILE
        smbmod.SHARES_FILE = os.path.join(work, "shares-syno.json")
        dsm_mp = os.path.join(work, "nas", "syno")
        os.makedirs(dsm_mp, exist_ok=True)
        photo = os.path.join(dsm_mp, "pic.jpg")
        Image.new("RGB", (800, 600), (10, 120, 200)).save(photo)
        with open(smbmod.SHARES_FILE, "w", encoding="utf-8") as f:
            json.dump([{"type": "dsm", "name": "群晖", "host": "nas.local", "port": 5001,
                        "https": True, "user": "abb", "password": "pw", "path": "photo",
                        "mountpoint": dsm_mp}], f)
        calls = []
        orig_thumb = synomod.DsmClient.get_thumbnail
        buf = io.BytesIO()
        Image.new("RGB", (320, 240), (10, 120, 200)).save(buf, format="JPEG")

        def fake_thumb(self, path, size="medium"):
            calls.append((path, size))
            return buf.getvalue()

        synomod.DsmClient.get_thumbnail = fake_thumb
        try:
            raw = a._syno_thumb(photo)
            assert raw == buf.getvalue(), "群晖缩略图没取到"
            assert calls and calls[0][0] == "/photo/pic.jpg", "DSM 路径映射不对：%s" % (calls,)
        finally:
            synomod.DsmClient.get_thumbnail = orig_thumb
            smbmod.SHARES_FILE = old_shares
        a._dsm_clients.clear()
    finally:
        imgmod.CACHE_DIR = old_cache_dir

    shutil.rmtree(work, ignore_errors=True)
    print("smoke ok：全部流程通过")


if __name__ == "__main__":
    main()
