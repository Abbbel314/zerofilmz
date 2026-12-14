#!/usr/bin/env python3
"""ZeroFilmz · 入口

原生 Linux 应用：直接写 /dev/fb0，直接读 /dev/input/event*，不依赖 X/Wayland。
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fm import app as appmod
from fm import config as cfgmod
from fm import display, keys, render


def probe(cfg):
    """上机第一件事：确认设备环境够不够跑起来。"""
    import glob
    import time

    print("== 运行环境检查 ==")
    print("Python      %s" % sys.version.split()[0])

    try:
        import numpy
        print("numpy       %s（RGB565 走向量化，快）" % numpy.__version__)
    except ImportError:
        print("numpy       未安装！界面会变慢约 27 倍，装一下：sudo apt install python3-numpy")

    print("中文字体    %s" % (cfg.get("_font_path") or "没找到！sudo apt install fonts-noto-cjk"))
    print("图标字体    %s" % (cfg.get("_icon_path") or "没找到！检查 assets/fonts/Phosphor-Fill.ttf"))

    dev = cfg["fb"].get("dev", "/dev/fb0")
    if not os.path.exists(dev):
        print("framebuffer %s 不存在" % dev)
        return 2
    try:
        fb = display.Framebuffer(dev, int(cfg["fb"].get("bits", 0) or 0),
                                 cfg["fb"].get("byteorder", "bgra"))
    except Exception as ex:
        print("framebuffer 打不开：%s（要 video 组权限）" % ex)
        return 3

    rend = render.Renderer(cfg)
    app = appmod.App(cfg, rend, display.NullDisplay(), keys.ScriptedReader([]))
    img = app.render()                       # 预热字形缓存
    t = time.time()
    for _ in range(10):
        img = app.render()
    t_render = (time.time() - t) / 10 * 1000
    t = time.time()
    for _ in range(10):
        data = display.pack(img, fb.bpp, fb.byteorder)
    t_pack = (time.time() - t) / 10 * 1000
    print("渲染一屏    %.1f ms" % t_render)
    print("打包一帧    %.1f ms（%d 字节）" % (t_pack, len(data)))

    kb = cfg.get("keyboard", "")
    if kb and os.path.exists(kb):
        print("键盘        %s" % kb)
    else:
        cands = sorted(glob.glob("/dev/input/event*"))
        print("键盘        %s 不存在，可用设备：%s" % (kb or "(未配置)", " ".join(cands) or "无"))

    print("提示        当前用户需在 video / input 组：sudo usermod -aG video,input $USER")
    fb.close()
    print("== 检查完毕 ==")
    return 0


def main():
    ap = argparse.ArgumentParser(description="ZeroFilmz 媒体文件管理器")
    ap.add_argument("--config", help="配置文件路径（默认同目录 config.json）")
    ap.add_argument("--fb", help="framebuffer 设备，默认 /dev/fb0")
    ap.add_argument("--keyboard", help="键盘 event 设备")
    ap.add_argument("--render-to", help="不显示，把当前界面存成 PNG（调试用）")
    ap.add_argument("--probe", action="store_true",
                    help="只检查运行环境（framebuffer / 键盘 / 字体 / numpy），不进界面")
    args = ap.parse_args()

    cfg = cfgmod.load(args.config)
    if args.fb:
        cfg["fb"]["dev"] = args.fb
    if args.keyboard:
        cfg["keyboard"] = args.keyboard

    if args.probe:
        return probe(cfg)

    if not cfg.get("_font_path"):
        print("[warn] 没找到中文字体，界面会显示方块。装一个：sudo apt install fonts-noto-cjk")

    rend = render.Renderer(cfg)

    dev = cfg["fb"].get("dev", "/dev/fb0")
    if args.render_to:
        disp = display.NullDisplay()
    elif os.path.exists(dev):
        disp = display.Framebuffer(dev, int(cfg["fb"].get("bits", 0) or 0),
                                   cfg["fb"].get("byteorder", "bgra"))
    else:
        print("[error] 找不到 %s，没有图形后端。用 --render-to 可以只导出界面图。" % dev)
        return 2

    reader = keys.EvdevReader(cfg.get("keyboard", ""))
    application = appmod.App(cfg, rend, disp, reader)

    if args.render_to:
        img = application.render()
        img.save(args.render_to)
        print("已导出", args.render_to)
        return 0

    try:
        application.run()
    except KeyboardInterrupt:
        disp.close()
        reader.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
