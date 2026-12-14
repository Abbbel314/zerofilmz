#!/usr/bin/env python3
"""生成应用图标（商店要求 128~512 正方形 PNG，推荐 256）。

配色与图形语言跟机身系统一致：Naive UI 深色底 #101014 + 主色薄荷绿 #63E2B7，
图标直接用系统内置的 Phosphor-Fill 字体，和界面里的图标同源。
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "assets")
sys.path.insert(0, HERE)

from fm import theme  # noqa: E402

BG = theme.rgb(theme.TOKENS["dark"]["body"])          # 101014
PRIMARY = theme.rgb(theme.TOKENS["dark"]["primary"])  # 63e2b7
CARD = theme.rgb(theme.TOKENS["dark"]["card"])        # 18181c
INFO = theme.rgb(theme.TOKENS["dark"]["info"])        # 70c0e8


def _glyph_mask(name, px):
    font = ImageFont.truetype(os.path.join(HERE, "assets", "fonts", "Phosphor-Fill.ttf"), px)
    big = Image.new("L", (px * 2, px * 2), 0)
    ImageDraw.Draw(big).text((px // 2, px // 2), theme.glyph(name), font=font, fill=255, anchor="lt")
    bbox = big.getbbox()
    return big.crop(bbox)


def app_icon(size=256):
    """方形画布 + 满幅深色底，中间一枚系统同源文件夹图标。"""
    s = size / 256.0
    im = Image.new("RGBA", (size, size), BG + (255,))

    # 一层很淡的卡片圆角，让图标在启动器里有“面”的感觉（不做出血透明）
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([int(28 * s), int(28 * s), int(228 * s), int(228 * s)],
                        radius=int(42 * s), fill=CARD + (255,))

    # 主图形：文件夹（Phosphor-Fill，与界面里的资源管理器图标一致）
    folder = _glyph_mask("folder", int(132 * s))
    im.paste(PRIMARY + (255,),
             (int(size / 2 - folder.width / 2), int(size / 2 - folder.height / 2) - int(6 * s)),
             folder)

    # 右下角一枚小芯片，暗示“挂载 NAS / 外部存储”
    chip = _glyph_mask("hard-drive", int(46 * s))
    im.paste(INFO + (255,),
             (int(size * 0.66), int(size * 0.66)), chip)
    return im


def main():
    os.makedirs(OUT, exist_ok=True)
    # 每个尺寸单独绘制，不用缩放——小图线条更锐利
    for size, name in [(512, "icon-512.png"), (256, "icon.png"), (128, "icon-128.png")]:
        app_icon(size).convert("RGB").save(os.path.join(OUT, name))

    # 商店读的是 packaging/icon.png（官方文档指定的路径），和 assets 里的 256 是同一张
    pkg = os.path.join(HERE, "packaging")
    os.makedirs(pkg, exist_ok=True)
    app_icon(256).convert("RGB").save(os.path.join(pkg, "icon.png"))

    print("图标已生成：assets/icon.png (256) / icon-128.png / icon-512.png")
    print("商店用：packaging/icon.png (256)")


if __name__ == "__main__":
    main()
