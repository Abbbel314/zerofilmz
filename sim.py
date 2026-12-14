#!/usr/bin/env python3
"""电脑上真跑这个文件管理器 —— 外观与官方 template_app 模拟器一致。

关于 template_app：那个可执行文件是官方 Template 的 C++/LVGL 模拟器，只能跑 LVGL 应用，
**没法加载 Python 代码**。但它用的机身外壳图是公开的（630×405，屏幕位在 155,21），
这里直接复用同一张外壳 + 同一套键位坐标，所以窗口看起来和 template_app 一模一样，
屏幕里跑的是我们自己的程序。

用法：
    python sim.py                      # 用 config.json 里第一个存在的存储位置
    python sim.py D:\\photos            # 指定起始目录
    python sim.py --plain              # 不画机身外壳，只把 320×170 屏幕放大
    python sim.py --appearance light    # 浅色外壳 + 浅色界面
    python sim.py --real-status         # 标题栏显示本机真实电量/WiFi

操作：机身上的键盘可以直接用鼠标点，电脑键盘也能用
    F/X 或 ↑↓ 上下    Z/C 或 ←→ 左右    4 打开 5 上级 6 预览 7 下载 8 菜单
    Enter 确认   Esc 返回（长按 3 秒退出）   Tab 切存储位置   字母键 跳转
    Ctrl+Q 退出   F12 存 PNG
"""
import argparse
import os
import sys
import time

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from fm import app as appmod
from fm import config as cfgmod
from fm import display, keys, render

W, H = render.W, render.H

# 官方模拟器外壳：630×405，屏幕贴在 (155, 21)，键盘从 (8,195) 起
SHELL_W, SHELL_H = 630, 405
SCREEN_XY = (155, 21)
SHELL_FILES = {
    "dark": os.path.join(HERE, "assets", "sim", "cp0-dark-simulator.png"),
    "light": os.path.join(HERE, "assets", "sim", "cp0-light-simulator.png"),
}

# 与 desktop_virtual_keypad.cpp 完全一致的键位表（11 列 × 4 行 + ESC/TAB）
KEY_COLS, KEY_ROWS = 11, 4
KEY_X, KEY_Y = 8, 195
KEY_W, KEY_H = 50, 47
COL_STEP, ROW_STEP = 57, 49
ESC_RECT = (8, 142, 67, 52)
TAB_RECT = (575, 142, 48, 52)

KEY_LAYOUT = [
    "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "backspace",
    None, "q", "w", "e", "r", "t", "y", "u", "i", "o", "p",
    None, "a", "s", "d", "f", "g", "h", "j", "k", "l", "enter",
    None, None, None, "z", "x", "c", "v", "b", "n", "m", "space",
]

KEYMAP = {
    "escape": "esc",
    "return": "enter",
    "kp enter": "enter",
    "backspace": "backspace",
    "space": "space",
    "tab": "tab",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "page up": "pageup", "page down": "pagedown",
    "home": "home", "end": "end",
}


def in_rect(x, y, rect):
    rx, ry, rw, rh = rect
    return rx <= x < rx + rw and ry <= y < ry + rh


def key_at(x, y):
    """窗口坐标 → (逻辑键, 键帽矩形)；点不到键返回 (None, None)。"""
    if in_rect(x, y, ESC_RECT):
        return "esc", ESC_RECT
    if in_rect(x, y, TAB_RECT):
        return "tab", TAB_RECT
    col = (x - KEY_X) // COL_STEP
    row = (y - KEY_Y) // ROW_STEP
    if 0 <= col < KEY_COLS and 0 <= row < KEY_ROWS:
        rect = (KEY_X + col * COL_STEP, KEY_Y + row * ROW_STEP, KEY_W, KEY_H)
        if in_rect(x, y, rect):
            key = KEY_LAYOUT[row * KEY_COLS + col]
            return (key, rect) if key else (None, rect)
    return None, None


def build_app(start_dir, appearance, real_status):
    os.environ["ZEROFILMZ_SIM"] = "1"        # 让 app 知道自己在模拟器里跑（挂载不可用）
    cfg = cfgmod.load()
    if appearance:
        cfg["appearance"] = appearance

    start_dir = os.path.abspath(os.path.expanduser(start_dir)) if start_dir else ""
    if not start_dir or not os.path.isdir(start_dir):
        for r in cfg.get("roots", []):
            p = os.path.expanduser(r["path"])
            if os.path.isdir(p):
                start_dir = p
                break
        else:
            start_dir = os.getcwd()

    name = os.path.basename(start_dir.rstrip("\\/")) or start_dir
    cfg["roots"] = [{"name": name, "path": start_dir}]
    cfg["download_dir"] = os.path.join(HERE, ".sim-download")

    R = render.Renderer(cfg)
    if not real_status:
        # 电脑上没有电池/WiFi 传感器，给一组假值让标题栏和机身一样
        R.status_override = {"battery": 76, "charging": False, "wifi": 3}

    return appmod.App(cfg, R, display.NullDisplay(), keys.ScriptedReader([])), start_dir


def map_event(e):
    """pygame 键盘事件 → 应用的逻辑键名（与机身 evdev 映射一致）。"""
    name = pygame.key.name(e.key)
    if name in KEYMAP:
        return KEYMAP[name]
    if e.unicode and len(e.unicode) == 1 and e.unicode.isprintable():
        return e.unicode.lower()
    return None


def run_script(app, script, prefix):
    """按脚本按键并逐帧存图（2 倍放大），不需要窗口，便于验证交互。"""
    os.makedirs(os.path.dirname(os.path.abspath(prefix)), exist_ok=True)
    steps = [s.strip() for s in script.split(",") if s.strip()]
    app.render()
    for i, key in enumerate(steps):
        app.handle(key)
        app.tick()
        img = app.render()
        out = "%s-%02d-%s.png" % (prefix, i + 1, key.replace("/", "_"))
        img.resize((img.width * 2, img.height * 2), 0).save(out)
        print("%-6s -> %s  (mode=%s)" % (key, os.path.basename(out), app.mode))
    return 0


def main():
    ap = argparse.ArgumentParser(description="CardputerZero 文件管理器 · 电脑端模拟器")
    ap.add_argument("path", nargs="?", help="起始目录")
    ap.add_argument("--plain", action="store_true", help="不画机身外壳，只放大屏幕")
    ap.add_argument("--scale", type=int, default=2, help="--plain 模式的放大倍数（默认 2）")
    ap.add_argument("--appearance", choices=["dark", "light"], help="配色")
    ap.add_argument("--real-status", action="store_true", help="显示本机真实电量/WiFi")
    ap.add_argument("--script", help="按键脚本（逗号分隔，如 8,5,x,x,4），执行后逐帧存图")
    ap.add_argument("--shots", default=os.path.join(HERE, "preview", "sim"),
                    help="--script 模式的输出前缀")
    args = ap.parse_args()

    # 高分屏下自己管缩放，否则窗口会被 DPI 拉伸裁切
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

    try:
        import pygame
    except ImportError:
        print("当前 Python 没有 pygame：%s" % sys.executable)
        print("装一下（任选其一）：")
        print("    pip install pygame-ce     # 新版 Python（3.14 等）只有这个有预编译包")
        print("    pip install pygame")
        return 1

    app, start_dir = build_app(args.path, args.appearance, args.real_status)

    if args.script:
        return run_script(app, args.script, args.shots)

    scale = max(1, min(4, args.scale))
    pygame.init()
    window = pygame.display.set_mode((SHELL_W, SHELL_H))   # 先开窗，convert_alpha 才能用

    shell = None
    if not args.plain:
        path = SHELL_FILES["light" if app.R.appearance == "light" else "dark"]
        try:
            shell = pygame.image.load(path).convert_alpha()
        except Exception as ex:
            print("[warn] 外壳图加载失败（%s），退化为 --plain 模式" % ex)

    if shell is not None:
        win_size = (SHELL_W, SHELL_H)
        screen_xy = SCREEN_XY
    else:
        win_size = (W * scale, H * scale)
        screen_xy = (0, 0)
        window = pygame.display.set_mode(win_size)
    pygame.display.set_caption(
        "NAS 文件 · CardputerZero 模拟器   点键盘或按 F/X Z/C 4-8   Ctrl+Q 退出")
    clock = pygame.time.Clock()

    pressed = None          # (键, 键帽矩形) —— 按下时高亮一下
    esc_down = 0            # 键盘 Esc 按下时刻；长按 3 秒退出（和真机一致）
    running = True
    shot = 0
    try:
        while running and app.running:
            if esc_down and time.monotonic() - esc_down >= 3.0:
                esc_down = 0
                app.handle("esc_hold")
                app.dirty = True
                continue
            for e in pygame.event.get():
                if e.type == pygame.QUIT:
                    running = False

                elif e.type == pygame.KEYDOWN:
                    mods = pygame.key.get_mods()
                    if e.key == pygame.K_q and (mods & pygame.KMOD_CTRL):
                        running = False
                        continue
                    if e.key == pygame.K_ESCAPE:
                        esc_down = time.monotonic()
                        continue
                    if e.key == pygame.K_F12:
                        shot += 1
                        out = os.path.join(HERE, "preview", "sim-shot-%d.png" % shot)
                        os.makedirs(os.path.dirname(out), exist_ok=True)
                        app.render().save(out)
                        app.notify("已保存 sim-shot-%d.png" % shot, "ok")
                        app.dirty = True
                        continue
                    key = map_event(e)
                    if key:
                        app.handle(key)
                        app.dirty = True

                elif e.type == pygame.KEYUP and e.key == pygame.K_ESCAPE:
                    if esc_down:
                        app.handle("esc" if time.monotonic() - esc_down < 3.0 else "esc_hold")
                        esc_down = 0
                        app.dirty = True

                elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 1 and shell is not None:
                    x, y = e.pos
                    if not in_rect(x, y, (screen_xy[0], screen_xy[1], W, H)):
                        key, rect = key_at(x, y)
                        if key:
                            pressed = (key, rect)
                            app.handle(key)
                            app.dirty = True

            app.tick()

            if app.dirty or pressed:
                ui = app.render()
                surf = pygame.image.frombytes(ui.tobytes(), ui.size, "RGB")
                if shell is not None:
                    window.blit(shell, (0, 0))
                    window.blit(surf, screen_xy)
                    if pressed:
                        px, py, pw, ph = pressed[1]
                        overlay = pygame.Surface((pw, ph), pygame.SRCALPHA)
                        overlay.fill((255, 255, 255, 70))
                        window.blit(overlay, (px, py))
                else:
                    window.blit(pygame.transform.scale(surf, win_size), (0, 0))
                pygame.display.flip()
                app.dirty = False
                pressed = None
            clock.tick(30)
    finally:
        app.media.stop()
        pygame.quit()

    print("目录：", start_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
