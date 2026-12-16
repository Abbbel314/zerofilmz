#!/usr/bin/env python3
"""生成应用图标（商店要求 128~512 正方形 PNG，推荐 256）。

2026-12-16 改版：原图标是 28..228 的深色圆角卡片 + 中间 132px 的小图形，
在启动器（APPLaunch）里缩到 50px 左右后深色卡片融进深色背景，图形只剩一小点。
现在改成图标区域全透明、只有大号浅蓝色文件夹（#8AC7FF），图形直接占满图标框；
右下角硬盘小标去掉了，整体更干净。
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "assets")
sys.path.insert(0, HERE)

from fm import theme  # noqa: E402

INK = (0x8A, 0xC7, 0xFF)      # 图形：浅蓝色（透明底，启动器深色背景上直接显图形）


def _glyph_mask(name, px):
    """把 Phosphor-Fill 字形渲染成裁掉空白的灰度蒙版。"""
    font = ImageFont.truetype(os.path.join(HERE, "assets", "fonts", "Phosphor-Fill.ttf"), int(px))
    big = Image.new("L", (int(px * 2), int(px * 2)), 0)
    ImageDraw.Draw(big).text((int(px * 0.5), int(px * 0.5)), theme.glyph(name),
                             font=font, fill=255, anchor="lt")
    bbox = big.getbbox()
    return big.crop(bbox)


def _fit_mask(name, target_w):
    """按目标宽度等比缩放字形蒙版。"""
    m = _glyph_mask(name, 256)
    w, h = m.size
    r = target_w / float(w)
    return m.resize((max(1, int(w * r)), max(1, int(h * r))), Image.LANCZOS)


def app_icon(size=256):
    """整块透明（不画任何底板）+ 大号浅蓝文件夹。"""
    ss = 4
    S = size * ss
    s = S / 256.0
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 主图形：文件夹（Phosphor-Fill，与界面里的资源管理器图标一致）
    folder = _fit_mask("folder", target_w=204 * s)
    fx = int(128 * s - folder.width / 2)
    fy = int(128 * s - folder.height / 2)
    im.paste(INK + (255,), (fx, fy), folder)

    return im.resize((size, size), Image.LANCZOS)


def main():
    os.makedirs(OUT, exist_ok=True)
    # 每个尺寸单独绘制，不用缩放——小图线条更锐利
    for size, name in [(512, "icon-512.png"), (256, "icon.png"), (128, "icon-128.png")]:
        app_icon(size).save(os.path.join(OUT, name))

    # 商店读的是 packaging/icon.png（官方文档指定的路径），和 assets 里的 256 是同一张
    pkg = os.path.join(HERE, "packaging")
    os.makedirs(pkg, exist_ok=True)
    app_icon(256).save(os.path.join(pkg, "icon.png"))

    print("图标已生成：assets/icon.png (256) / icon-128.png / icon-512.png")
    print("商店用：packaging/icon.png (256)")


if __name__ == "__main__":
    main()
