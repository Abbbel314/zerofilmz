#!/usr/bin/env python3
"""电脑端预览：造一份假数据，把 320×170 的每个界面渲染成 PNG。

用法：python preview.py
输出：preview/*.png（原尺寸）与 preview/2x/*.png（放大两倍看清细节）
"""
import os
import sys

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from fm import app as appmod
from fm import config as cfgmod
from fm import display, keys, render

DEMO = os.path.join(HERE, ".demo")
OUT = os.path.join(HERE, "preview")

# 演示用的「看起来像真的」文件大小（真文件只放几十字节，免得占盘）
FAKE_SIZE = {
    "沙丘2.2024.2160p.mkv": 19_300_000_000,
    "奥本海默.2023.1080p.mp4": 6_400_000_000,
    "三体.S01E01.mkv": 3_100_000_000,
    "LVGL 入门 01.mp4": 820_000_000,
    "2024 春节旅行.mp4": 2_250_000_000,
    "屏幕录制 11-26.mkv": 356_000_000,
    "旅行清单.txt": 2_048,
    "5245-012.jpg": 8_420_000,
    "5245-013.jpg": 9_100_000,
    "5245-014.jpg": 7_650_000,
    "说明.md": 1_280,
}


def _touch(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write((text or "placeholder").encode("utf-8"))


def _image(path, size, title, c1, c2):
    im = Image.new("RGB", size, c1)
    d = ImageDraw.Draw(im)
    for y in range(size[1]):
        t = y / size[1]
        col = tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))
        d.line([(0, y), (size[0], y)], fill=col)
    d.ellipse([size[0] * 0.58, size[1] * 0.08, size[0] * 0.92, size[1] * 0.52],
              fill=tuple(min(255, int(c + 60)) for c in c2))
    d.rectangle([0, size[1] * 0.72, size[0], size[1]], fill=(0, 0, 0))
    d.text((size[0] * 0.05, size[1] * 0.80), title, fill=(240, 240, 240))
    im.save(path, quality=88)


def make_demo():
    v = os.path.join(DEMO, "nas", "video")
    for d in ["电影", "剧集", "教程 2024", "家庭录像"]:
        os.makedirs(os.path.join(v, d), exist_ok=True)
    _touch(os.path.join(v, "电影", "沙丘2.2024.2160p.mkv"))
    _touch(os.path.join(v, "电影", "奥本海默.2023.1080p.mp4"))
    _touch(os.path.join(v, "剧集", "三体.S01E01.mkv"))
    _touch(os.path.join(v, "教程 2024", "LVGL 入门 01.mp4"))
    _touch(os.path.join(v, "2024 春节旅行.mp4"))
    _touch(os.path.join(v, "屏幕录制 11-26.mkv"))
    _touch(os.path.join(v, "旅行清单.txt"), "护照\n充电器\n相机电池\n")

    p = os.path.join(DEMO, "nas", "pictures", "2024 胶片", "徕卡M6")
    os.makedirs(p, exist_ok=True)
    _image(os.path.join(p, "5245-012.jpg"), (1600, 1067), "Ningbo 2024", (26, 44, 60), (196, 152, 108))
    _image(os.path.join(p, "5245-013.jpg"), (1600, 1067), "Portra 400", (56, 32, 40), (232, 178, 140))
    _image(os.path.join(p, "5245-014.jpg"), (1200, 1600), "Frame 14", (22, 40, 34), (150, 190, 160))
    with open(os.path.join(DEMO, "nas", "pictures", "2024 胶片", "说明.md"), "w", encoding="utf-8") as f:
        f.write("""2024 胶片归档说明

这卷用的是 Kodak Portra 400，南京 - 宁波来回。
扫描仪：Noritsu HS-1800，去色罩参数见 photo-decast 技能。

注意事项：
1. 原图不要覆盖，先备份到 #backup 目录
2. 高光过曝的三张已单独处理
3. 相册数据在 NAS 的 web/album-data 目录下

Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod
tempor incididunt ut labore et dolore magna aliqua. Ut enim ad minim veniam,
quis nostrud exercitation ullamco laboris nisi ut aliquip ex ea commodo.
""")


class FakeMedia:
    """预览用：冒充一个正在播放的播放器。"""

    def __init__(self, pos=83.0, dur=245.0, paused=False):
        self._pos, self.duration, self.paused = pos, dur, paused

    def playing(self):
        return True

    def position(self):
        return self._pos

    def progress(self):
        return max(0.0, min(1.0, self._pos / self.duration)) if self.duration else 0.0

    def engine(self):
        return "mpv"


def patch_sizes(a):
    for e in a.entries:
        if e.name in FAKE_SIZE:
            e.size = FAKE_SIZE[e.name]


def make_cfg():
    cfg = cfgmod.load()
    cfg["_fixed_time"] = "20:41"
    cfg["roots"] = [
        {"name": "视频", "path": os.path.join(DEMO, "nas", "video")},
        {"name": "照片", "path": os.path.join(DEMO, "nas", "pictures")},
        {"name": "本机", "path": os.path.expanduser("~")},
    ]
    cfg["download_dir"] = os.path.join(DEMO, "Download")
    return cfg


def save(img, name, out):
    os.makedirs(out, exist_ok=True)
    os.makedirs(os.path.join(out, "2x"), exist_ok=True)
    img.save(os.path.join(out, name + ".png"))
    img.resize((img.width * 2, img.height * 2), Image.NEAREST).save(
        os.path.join(out, "2x", name + ".png"))


def main():
    make_demo()
    cfg = make_cfg()
    R = render.Renderer(cfg)
    # 预览时假装机身状态：WiFi 满格、电量 76%（系统标题栏的样子）
    R.status_override = {"battery": 76, "charging": False, "wifi": 3}
    a = appmod.App(cfg, R, display.NullDisplay(), keys.ScriptedReader([]))

    patch_sizes(a)
    save(a.render(), "01-browser", OUT)

    a.cursor, a.scroll = 2, 0
    save(a.render(), "02-browser-select", OUT)

    a.open_menu()
    a.menu_idx = 3
    save(a.render(), "03-menu", OUT)

    a.mode = "browse"
    a.cursor = 0
    a.ask("删除确认", ["真的删除 “电影” 吗？", "删除后无法恢复"], ["取消", "删除"],
          lambda ok: None)
    a.dialog_idx = 1
    save(a.render(), "04-confirm", OUT)

    a.mode = "browse"
    a.cursor = 0
    a.ask_input("重命名", "电影", lambda v: None)
    save(a.render(), "05-input", OUT)

    a.mode = "browse"
    a.switch_root(1)
    a.enter_dir(os.path.join(DEMO, "nas", "pictures", "2024 胶片", "徕卡M6"))
    patch_sizes(a)
    a.cursor = 0
    a.preview(os.path.join(a.path, "5245-013.jpg"), a.entries[0])
    save(a.render(), "06-viewer", OUT)

    a.mode = "browse"
    a.enter_dir(os.path.join(DEMO, "nas", "pictures", "2024 胶片"))
    for i, e in enumerate(a.entries):
        if e.name == "说明.md":
            a.cursor = i
            a.open_text(os.path.join(a.path, e.name), e.name)
            break
    save(a.render(), "07-text", OUT)

    a.mode = "browse"
    a.switch_root(0)
    patch_sizes(a)
    a.cursor = 0
    target = [e for e in a.entries if e.kind == "video"]
    e = target[0] if target else a.entries[0]
    a.show_info(e, os.path.join(a.path, e.name))
    save(a.render(), "08-info", OUT)

    a.mode = "browse"
    a.open_roots()
    save(a.render(), "09-roots", OUT)

    a.mode = "help"
    save(a.render(), "10-help", OUT)

    # ---- 网络共享（SMB / NFS / FTP / 群晖）
    from fm import smb as smbmod
    real_mounted = smbmod.is_mounted
    smbmod.is_mounted = lambda p: "家里" in str(p)
    a.shares = [
        {"type": "smb", "name": "家里 NAS", "host": "192.168.1.111",
         "path": "video", "user": "admin", "password": "secret"},
        {"type": "nfs", "name": "NFS 视频", "host": "192.168.1.111",
         "path": "/volume1/video", "version": "3"},
        {"type": "ftp", "name": "老路由", "host": "192.168.1.1", "path": "usb",
         "port": 21, "user": "root", "password": "secret"},
        {"type": "syno", "name": "群晖", "host": "syno.local", "path": "home",
         "port": 5006, "user": "abb", "password": "secret", "https": True},
    ]
    a.mode = "smb"
    a.smb_cursor = 0
    a.smb_scroll = 0
    save(a.render(), "14-smb-list", OUT)

    # 协议选择
    a.mode = "smbtype"
    a.type_cursor = 0
    save(a.render(), "15-conn-type", OUT)

    # SMB 表单（编辑）
    a.mode = "smbform"
    a.form_is_new = False
    a.form_share = dict(a.shares[0])
    a.form_field = 2
    a.form_scroll = 0
    save(a.render(), "16-smb-form", OUT)

    # NFS 表单
    a.form_is_new = True
    a.form_share = dict(a.shares[1], name="", user="")
    a.form_field = 2
    save(a.render(), "17-nfs-form", OUT)

    # 群晖表单（滚到底部）
    a.form_share = dict(a.shares[3])
    a.form_is_new = False
    a.form_field = 6
    a.form_scroll = 2
    save(a.render(), "18-syno-form", OUT)

    a.shares = []
    smbmod.is_mounted = real_mounted
    a.mode = "browse"

    # 音频播放界面
    a.mode = "browse"
    a.switch_root(2)
    a._audio_list = ["01 晴天.flac", "02 七里香.flac", "03 夜的第七章.flac"]
    a._audio_idx = 0
    a.audio_name = "03 夜的第七章.flac"
    a.audio_album = "叶惠美"
    a.media = FakeMedia(83.0, 245.0, paused=False)
    a.mode = "audio"
    save(a.render(), "11-audio", OUT)

    a.media = FakeMedia(132.0, 245.0, paused=True)
    save(a.render(), "12-audio-paused", OUT)

    a.media = FakeMedia(0, 0)
    a.media = type("M", (), {"playing": lambda s: True, "position": lambda s: 0,
                             "duration": 0, "progress": lambda s: 0, "paused": False,
                             "engine": lambda s: "ffplay"})()
    save(a.render(), "13-audio-unknown-length", OUT)

    print("预览图已输出到", OUT)


if __name__ == "__main__":
    main()
