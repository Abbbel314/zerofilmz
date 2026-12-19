"""界面渲染：320×170，纯 PIL 绘制，不依赖 LVGL。

视觉规范与机身系统内置界面保持一致（来源见 fm/theme.py）：
  0..29     标题栏 30px：标题 14 粗体 + 右侧 WiFi/电量/时间
  30..139   内容区 110px：5 行 × 22px
  140..169  导航栏 30px：正对机身 4~8 五个键

小字号中文直接渲染会被 FreeType 的网格对齐切掉字顶，所以文字统一走
「3 倍超采样 + LANCZOS 缩放」，并缓存字形位图；图标按墨迹包围盒居中。
"""
import os
import time

from PIL import Image, ImageDraw, ImageFont

from . import status as devstatus
from . import smb, theme

TYPE_ICON = {"smb": "hard-drive", "nfs": "hard-drive",
             "ftp": "download", "dsm": "hard-drive", "syno": "wifi-high"}
from .theme import (BODY_H, BODY_Y, H, NAV_H, NAV_KEY_X, PANEL_H, PANEL_W,
                    RADIUS, ROW, ROWS, TITLE_H, W)

SS_TEXT = 3          # 文字超采样倍数
SS_ICON = 4          # 图标超采样倍数


def _code_point(ch):
    return ord(ch)


class Renderer:
    def __init__(self, cfg):
        self.cfg = cfg
        self.refresh_theme(cfg)
        self.font_path = cfg.get("_font_path")
        self.bold_path = cfg.get("_bold_path") or self.font_path
        self.icon_path = cfg.get("_icon_path")
        self._fonts = {}
        self._masks = {}
        self._icons = {}
        self._img = None
        self.status_override = None      # 预览时注入假的电量/WiFi
        self.fixed_time = cfg.get("_fixed_time") or ""

    def refresh_theme(self, cfg=None):
        """改完 appearance 后重算颜色：字体缓存不动，只换配色。"""
        if cfg is not None:
            self.cfg = cfg
        self.c, self.appearance, self.theme_source = theme.resolve_machine(self.cfg)
        return self.appearance

    # ---------------------------------------------------------------- 字体

    def font(self, size, bold=False, icon=False):
        key = (size, bold, icon)
        f = self._fonts.get(key)
        if f is not None:
            return f
        path = self.icon_path if icon else (self.bold_path if bold else self.font_path)
        if path:
            try:
                f = ImageFont.truetype(path, size)
            except OSError:
                f = ImageFont.load_default()
        else:
            f = ImageFont.load_default()
        self._fonts[key] = f
        return f

    def textlength(self, text, size, bold=False):
        try:
            return self.font(size, bold).getlength(text)
        except Exception:
            return len(text) * size * 0.6

    def _mask(self, text, size, bold=False):
        key = (text, size, bold)
        got = self._masks.get(key)
        if got is not None:
            return got
        ss = SS_TEXT if size <= 15 else 2
        px = size * ss
        f = self.font(px, bold)
        ascent, descent = f.getmetrics()
        wpx = int(f.getlength(text)) + 4
        hpx = ascent + descent + 2
        tmp = Image.new("L", (max(2, wpx), max(2, hpx)), 0)
        ImageDraw.Draw(tmp).text((2, 1), text, font=f, fill=255, anchor="la")
        out = tmp.resize((max(1, wpx // ss), max(1, hpx // ss)), Image.LANCZOS)
        if len(self._masks) > 800:
            self._masks.clear()
        self._masks[key] = out
        return out

    def t(self, d, xy, text, size, color, anchor="la", bold=False):
        """画文字。anchor 语义同 PIL：l/r + t/m/b。"""
        if not text:
            return
        mask = self._mask(text, size, bold)
        w, h = mask.size
        x, y = xy
        px = x
        py = y
        if anchor[0] == "m":
            px = x - w / 2
        elif anchor[0] == "r":
            px = x - w
        if anchor[1] == "m":
            py = y - h / 2
        elif anchor[1] == "b":
            py = y - h
        base = self._img if self._img is not None else getattr(d, "_image", None)
        if base is None:
            d.text((px, py), text, font=self.font(size, bold), fill=color, anchor="la")
            return
        base.paste(color, (int(round(px)), int(round(py))), mask)

    def fit(self, text, size, maxw, bold=False):
        """按像素宽度截断并加省略号。"""
        if maxw <= 0:
            return ""
        if self.textlength(text, size, bold) <= maxw:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.textlength(text[:mid] + "…", size, bold) <= maxw:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo] + "…" if lo else "…"

    # ---------------------------------------------------------------- 图标

    def _icon_mask(self, ch, size):
        key = (ch, size)
        got = self._icons.get(key)
        if got is not None:
            return got
        f = self.font(size * SS_ICON, icon=True)
        ss = SS_ICON
        big = Image.new("L", (size * ss + 8, size * ss + 8), 0)
        ImageDraw.Draw(big).text((4, 4), ch, font=f, fill=255, anchor="lt")
        bbox = big.getbbox()
        if bbox:
            big = big.crop(bbox)
        out = big.resize((max(1, big.width // ss), max(1, big.height // ss)), Image.LANCZOS)
        if len(self._icons) > 200:
            self._icons.clear()
        self._icons[key] = out
        return out

    def glyph(self, d, name, cx, cy, size, color, anchor="mm"):
        """按墨迹包围盒居中画图标，避免不同图形视觉重心不一致。"""
        if not name:
            return
        mask = self._icon_mask(theme.glyph(name), size)
        w, h = mask.size
        px = cx - w / 2 if anchor[0] == "m" else (cx - w if anchor[0] == "r" else cx)
        if anchor[1] == "m":
            py = cy - h / 2
        elif anchor[1] == "b":
            py = cy - h
        else:
            py = cy
        base = self._img
        if base is None:
            return
        base.paste(color, (int(round(px)), int(round(py))), mask)

    # ---------------------------------------------------------------- 基础

    def canvas(self, bg=None, reuse=False):
        """reuse=True 时在现有 _img 上继续画（弹窗叠在底层页面上）。"""
        if reuse and self._img is not None and self._img.size == (W, H):
            return self._img, ImageDraw.Draw(self._img)
        img = Image.new("RGB", (W, H), bg or self.c["body"])
        self._img = img
        return img, ImageDraw.Draw(img)

    def dim(self, alpha=0.55):
        """整屏压暗（弹窗底衬）。"""
        img = self._img
        img.paste(Image.blend(img, Image.new("RGB", (W, H), self.c["scrim"]), alpha))

    def panel(self, d, w=PANEL_W, h=PANEL_H, fill=None, border=True):
        """居中面板：圆角 6、1px 描边，和系统 help_popup 一致。"""
        c = self.c
        x0 = (W - w) // 2
        y0 = (H - h) // 2
        d.rounded_rectangle([x0, y0, x0 + w, y0 + h], radius=RADIUS,
                            fill=fill or c["card"],
                            outline=c["border"] if border else None)
        return x0, y0, x0 + w, y0 + h

    def clock(self):
        return self.fixed_time or time.strftime("%H:%M")

    def status(self):
        if self.status_override is not None:
            return self.status_override
        try:
            return devstatus.read()
        except Exception:
            return {}

    # ---------------------------------------------------------------- 标题栏

    def titlebar(self, d, title, right="", status=None):
        c = self.c
        cy = TITLE_H / 2
        d.rectangle([0, 0, W, TITLE_H], fill=c["action"])

        st = status if status is not None else self.status()
        x = W - 6
        # 时间（系统 14px，右对齐到 -5）
        clock = self.clock()
        self.t(d, (x, cy), clock, 14, c["text"], "rm")
        x -= self.textlength(clock, 14) + 7
        # 电量百分比 + 图标
        bat = st.get("battery") if st else None
        if bat is not None:
            pct = "%d%%" % bat
            self.t(d, (x, cy), pct, 12, c["text"], "rm")
            x -= self.textlength(pct, 12) + 4
            self.glyph(d, theme.battery_glyph(bat, st.get("charging", False)), x - 8, cy, 16, c["text"])
            x -= 20
        # WiFi
        wifi = st.get("wifi") if st else None
        if wifi:
            self.glyph(d, theme.wifi_glyph(wifi), x - 8, cy, 16, c["text"])
            x -= 20
        # 页码之类的角标（系统用带底色的 page badge）
        if right:
            rw = self.textlength(right, 11) + 10
            d.rounded_rectangle([x - rw, cy - 8, x, cy + 8], radius=3, fill=c["button"])
            self.t(d, (x - rw / 2, cy), right, 11, c["primary"], "mm")
            x -= rw + 6

        self.t(d, (8, cy), self.fit(title, 14, max(60, x - 12), True), 14, c["text"], "lm", bold=True)
        return x

    # ---------------------------------------------------------------- 导航栏

    def navbar(self, d, actions):
        """底部五个动作，正对机身 4~8 键。

        actions 每项可以是：
          "打开"            → 键帽 4..8 + 文字
          ("⏎", "确认")     → 自定义键帽
          "" / "-" / None   → 空位
        返回不可用项自动用灰色。
        """
        c = self.c
        top = H - NAV_H
        d.rectangle([0, top, W, H], fill=c["action"])
        for i in range(5):
            item = actions[i] if i < len(actions) else None
            if not item or item == "-":
                continue
            if isinstance(item, tuple):
                cap, label = item[0], item[1]
            else:
                cap, label = str(i + 4), item.lstrip("-")
            off = label.startswith("-")
            cap_col = c["disabled"] if off else c["primary"]
            txt_col = c["disabled"] if off else c["text"]
            cx = NAV_KEY_X[i]
            cap_w = self.textlength(cap, 13, True)
            gap = 5 if label else 0
            size = 12
            for size in (12, 11, 10):
                if not label or cap_w + gap + self.textlength(label, size) <= 52:
                    break
            txt_w = self.textlength(label, size) if label else 0
            x = cx - (cap_w + gap + txt_w) / 2
            self.t(d, (x, top + NAV_H / 2), cap, 13, cap_col, "lm", bold=True)
            if label:
                self.t(d, (x + cap_w + gap, top + NAV_H / 2), label, size, txt_col, "lm")

    def frame(self, d, title, actions, right="", status=None):
        self.titlebar(d, title, right, status)
        self.navbar(d, actions)

    # ---------------------------------------------------------------- 通用件

    def empty_state(self, d, lines, icon="folder-open"):
        c = self.c
        cy = BODY_Y + BODY_H / 2
        self.glyph(d, icon, W / 2, cy - 22, 30, c["disabled"])
        for i, line in enumerate(lines[:2]):
            self.t(d, (W / 2, cy + 6 + i * 17), line, 12 if i == 0 else 11,
                   c["text"] if i == 0 else c["disabled"], "mm")

    def scrollbar(self, d, total, cursor, visible=ROWS, top=None, bottom=None, x=None):
        c = self.c
        if total <= visible:
            return
        top = BODY_Y + 2 if top is None else top
        bottom = H - NAV_H - 2 if bottom is None else bottom
        h = bottom - top
        thumb = max(14, int(h * visible / total))
        pos = int((h - thumb) * (cursor / max(1, total - visible)))
        x = W - 4 if x is None else x
        d.rounded_rectangle([x - 1, top, x + 1, top + thumb + pos], radius=1, fill=c["body"])
        d.rounded_rectangle([x - 1, top + pos, x + 1, top + pos + thumb], radius=1,
                            fill=theme.mix(c["body"], c["primary"], 0.55))

    def toast(self, d, text, tone="normal"):
        c = self.c
        if not text:
            return
        w = min(W - 20, self.textlength(text, 12) + 20)
        h = 22
        x0 = (W - w) / 2
        y0 = H - NAV_H - h - 8
        d.rounded_rectangle([x0, y0, x0 + w, y0 + h], radius=10, fill=c["card"],
                            outline=c["border"])
        col = c["error"] if tone == "error" else (c["success"] if tone == "ok" else c["text"])
        self.t(d, (W / 2, y0 + h / 2), self.fit(text, 12, w - 14), 12, col, "mm")

    def hold_banner(self, img, elapsed, total):
        """长按 ESC 退出倒计时：顶部胶囊 + 进度条，叠在任意界面之上。"""
        c = self.c
        d = ImageDraw.Draw(img)
        frac = max(0.0, min(1.0, elapsed / max(0.01, total)))
        remain = max(0.0, total - elapsed)
        text = "继续按住退出 %.1fs" % remain
        w = min(W - 24, max(160, self.textlength(text, 11) + 28))
        h = 28
        x0 = (W - w) / 2
        y0 = BODY_Y + 4
        d.rounded_rectangle([x0, y0, x0 + w, y0 + h], radius=10,
                            fill=c["card"], outline=c["border"])
        self.t(d, (W / 2, y0 + 9), text, 11, c["text"], "mm")
        bx0, bx1 = x0 + 10, x0 + w - 10
        by = y0 + h - 7
        d.rounded_rectangle([bx0, by, bx1, by + 3], radius=1, fill=c["track"])
        fw = int((bx1 - bx0) * frac)
        if fw > 2:
            d.rounded_rectangle([bx0, by, bx0 + fw, by + 3], radius=1, fill=c["primary"])
        return img

    # ---------------------------------------------------------------- 列表行

    def row(self, d, y, icon, color, label, right="", selected=False,
            label_color=None, right_glyph=None, bold=False):
        c = self.c
        if selected:
            d.rounded_rectangle([6, y + 1, W - 6, y + ROW - 1], radius=RADIUS, fill=c["sel_row"])
        cy = y + ROW / 2
        if icon:
            self.glyph(d, icon, 19, cy, 18, c[color] if isinstance(color, str) else color)
        rw = 0
        if right:
            rw = self.textlength(right, 11) + 10
            self.t(d, (W - 10, cy), right, 11, c["disabled"], "rm")
        elif right_glyph:
            rw = 16
            self.glyph(d, right_glyph, W - 15, cy, 13, c["disabled"])
        self.t(d, (34, cy), self.fit(label, 14, W - 34 - rw - 4, bold), 14,
               label_color or c["text"], "lm", bold=bold)

    # ---------------------------------------------------------------- 主界面

    def browser(self, app):
        c = self.c
        img, d = self.canvas()
        right = ""
        if app.jump_text:
            right = "/" + app.jump_text
        elif app.media.playing():
            right = "♪"
        self.frame(d, app.title(), app.footer_actions(), right=right)

        if app.error:
            self.empty_state(d, [app.error, "ESC 退回上一级"], icon="warning")
        elif not app.entries:
            self.empty_state(d, ["这里什么都没有", "按 8 打开菜单"])
        else:
            for i in range(ROWS):
                idx = app.scroll + i
                if idx >= len(app.entries):
                    break
                e = app.entries[idx]
                icon, tone = theme.kind_icon(e.kind)
                self.row(d, BODY_Y + i * ROW, icon, tone, getattr(e, "disp", e.name),
                         right="" if e.is_dir else e.size_text,
                         right_glyph="caret-right" if e.is_dir else None,
                         selected=idx == app.cursor)

        self.scrollbar(d, len(app.entries), app.cursor)
        self.toast(d, app.message, app.message_tone)
        return img

    # ---------------------------------------------------------------- 菜单

    def menu(self, app):
        c = self.c
        img, d = self.canvas()
        self.frame(d, "菜单", [("4", "选择"), ("5", "关闭")],
                   right="%d/%d" % (app.menu_idx + 1, max(1, len(app.menu_items))))
        for i in range(ROWS):
            idx = app.menu_scroll + i
            if idx >= len(app.menu_items):
                break
            item = app.menu_items[idx]
            label = item[0]
            hint = item[1] if len(item) > 1 else ""
            tone = "error" if label == "删除" else "text"
            self.row(d, BODY_Y + i * ROW, theme.menu_icon(label),
                     "primary" if label == "正在播放" else ("error" if label == "删除" else "text"),
                     label, right=hint, selected=idx == app.menu_idx,
                     label_color=c[tone])
        self.scrollbar(d, len(app.menu_items), app.menu_scroll)
        self.toast(d, app.message, app.message_tone)
        return img

    # ---------------------------------------------------------------- 存储位置

    def roots(self, app):
        c = self.c
        img, d = self.canvas()
        self.frame(d, "存储位置", [("4", "切换"), ("5", "关闭")])
        for j in range(ROWS):
            i = app.root_scroll + j
            if i >= len(app.roots):
                break
            r = app.roots[i]
            y = BODY_Y + j * ROW
            sel = i == app.root_cursor
            if sel:
                d.rounded_rectangle([6, y + 1, W - 6, y + ROW - 1], radius=RADIUS, fill=c["sel_row"])
            cy = y + ROW / 2
            local = r["path"].rstrip("/") in ("~", os.path.expanduser("~"))
            self.glyph(d, "house" if local else "folder", 19, cy, 18, c["primary"])
            path = r["path"]
            path_max = 152
            pw = min(self.textlength(path, 11), path_max) + 10
            self.t(d, (W - 10, cy), self.fit(path, 11, path_max), 11, c["disabled"], "rm")
            self.t(d, (34, cy), self.fit(r["name"], 14, W - 34 - pw - 6), 14, c["text"], "lm")
        self.scrollbar(d, len(app.roots), app.root_scroll)
        self.toast(d, app.message, app.message_tone)
        return img

    # ---------------------------------------------------------------- 网络共享

    def smb(self, app):
        c = self.c
        img, d = self.canvas()
        n = len(app.shares)
        self.frame(d, "网络共享", app.footer_actions(),
                   right=("%d 个" % n) if n else "")
        if not n:
            self.empty_state(d, ["还没有网络连接", "按 8 新建一个连接"],
                             icon="wifi-high")
        else:
            for i in range(ROWS):
                idx = app.smb_scroll + i
                if idx >= n:
                    break
                sh = app.shares[idx]
                y = BODY_Y + i * ROW
                sel = idx == app.smb_cursor
                if sel:
                    d.rounded_rectangle([6, y + 1, W - 6, y + ROW - 1],
                                        radius=RADIUS, fill=c["sel_row"])
                cy = y + ROW / 2
                mounted = smb.is_mounted(smb.mountpoint_of(sh))
                dot = c["success"] if mounted else c["disabled"]
                d.ellipse([14, cy - 4, 22, cy + 4], fill=dot)

                target = smb.target(sh)
                tw = min(self.textlength(target, 11), 150)
                self.t(d, (W - 10, cy), self.fit(target, 11, 150), 11,
                       c["disabled"], "rm")
                name = smb.display_name(sh)
                self.t(d, (28, cy), self.fit(name, 14, max(30, W - 28 - tw - 12)),
                       14, c["text"], "lm")
        self.scrollbar(d, n, app.smb_scroll)
        self.toast(d, app.message, app.message_tone)
        return img

    def smbtype(self, app):
        c = self.c
        img, d = self.canvas()
        self.frame(d, "选连接方式", app.footer_actions())
        for i in range(ROWS):
            idx = getattr(app, "type_scroll", 0) + i
            if idx >= len(smb.TYPE_ORDER):
                break
            kind = smb.TYPE_ORDER[idx]
            info = smb.TYPE_INFO[kind]
            y = BODY_Y + i * ROW
            sel = idx == app.type_cursor
            if sel:
                d.rounded_rectangle([6, y + 1, W - 6, y + ROW - 1],
                                    radius=RADIUS, fill=c["sel_row"])
            cy = y + ROW / 2
            self.glyph(d, TYPE_ICON.get(kind, "hard-drive"), 19, cy, 18, c["primary"])
            self.t(d, (32, cy), info["label"], 14,
                   c["text"] if sel else c["text"], "lm")
            self.t(d, (W - 26, cy), self.fit(info["hint"], 11, 104), 11,
                   c["disabled"], "rm")
            if sel:
                self.glyph(d, "caret-right", W - 14, cy, 12, c["primary"])
        self.toast(d, app.message, app.message_tone)
        return img

    def smbform(self, app):
        c = self.c
        img, d = self.canvas()
        sh = app.form_share or {}
        kind = sh.get("type", "smb")
        # 标题带上协议名，免得「新建连接」页和类型选择页看起来一模一样
        title = ("新建 " if getattr(app, "form_is_new", True) else "编辑 ") + smb.type_label(sh)
        self.frame(d, title, app.footer_actions())

        fields = smb.fields_of(sh)
        start = getattr(app, "form_scroll", 0)
        for i in range(ROWS):
            idx = start + i
            if idx >= len(fields):
                break
            key, label = fields[idx]
            y = BODY_Y + i * ROW
            sel = idx == app.form_field
            if sel:
                d.rounded_rectangle([6, y + 1, W - 6, y + ROW - 1],
                                    radius=RADIUS, fill=c["sel_row"])
            cy = y + ROW / 2
            self.t(d, (14, cy), label, 12, c["disabled"], "lm")

            if key == "https":
                on = sh.get("https", True)
                val, empty = ("开" if on else "关"), False
                col = c["primary"] if on else c["text"]
            elif key == "version":
                val, empty = str(sh.get("version") or "3"), False
                col = c["text"]
            elif key == "port":
                p = sh.get("port") or 0
                val = str(p) if p else "默认 %d" % smb.default_port(sh.get("type", "smb"))
                empty = not p
                col = c["disabled"] if empty else c["text"]
            elif key == "password":
                pw = sh.get("password") or ""
                val = "*" * min(len(pw), 20) if pw else "—"
                empty = not pw
                col = c["disabled"] if empty else c["text"]
            else:
                val = (sh.get(key) or "").strip()
                empty = not val
                if empty:
                    val = "直接输入" if sel else "—"
                col = c["disabled"] if empty else c["text"]

            self.t(d, (72, cy), self.fit(val, 13, W - 88), 13, col, "lm")
            if sel:
                hint = "" 
                if key in ("version", "https"):
                    hint = "← → 切换"
                elif key == "password":
                    hint = ""
                if hint:
                    self.t(d, (W - 16, cy), self.fit(hint, 10, 62), 10, c["disabled"], "rm")
                else:
                    self.glyph(d, "caret-right", W - 14, cy, 12, c["primary"])

        # 字段多于一屏时给个滚动条
        self.scrollbar(d, len(fields), app.form_field,
                       visible=ROWS, top=BODY_Y + 2, bottom=H - NAV_H - 2)
        self.toast(d, app.message, app.message_tone)
        return img

    def busy(self, app):
        c = self.c
        img, d = self.canvas()
        self.frame(d, "请稍候", [])
        cy = BODY_Y + BODY_H / 2
        self.glyph(d, "refresh", W / 2, cy - 18, 26, c["primary"])
        self.t(d, (W / 2, cy + 14), self.fit(app.busy_label or "处理中…", 12, W - 24),
               12, c["text"], "mm")
        return img

    # ---------------------------------------------------------------- 文本

    def text_view(self, app):
        c = self.c
        img, d = self.canvas()
        self.frame(d, app.viewer_name, app.footer_actions(), right=app.text_percent())
        line_h = 15
        for i in range(app.text_rows()):
            idx = app.text_scroll + i
            if idx >= len(app.text_lines):
                break
            self.t(d, (10, BODY_Y + 3 + i * line_h), app.text_lines[idx], 13, c["text"], "lt")
        self.toast(d, app.message, app.message_tone)
        return img

    # ---------------------------------------------------------------- 图片

    @staticmethod
    def zoom_size(w, h, zoom):
        """等比例放大后的尺寸：宽高同乘倍率，绝不各拉到屏幕尺寸造成变形。"""
        z = max(1.0, float(zoom or 1.0))
        return max(1, int(round(w * z))), max(1, int(round(h * z)))

    @staticmethod
    def _paste_zoom(dst, src, px=0.5, py=0.5):
        """等比把 src 贴到 dst：超出屏幕的方向按 pan 裁剪，没填满的方向居中留黑边。
        src 本身已按目标宽高比缩放好，这里只做裁剪/居中，任何时候都不拉伸。"""
        sw, sh = src.size
        dw, dh = dst.size
        if sw > dw:
            ox = -int((sw - dw) * px)
        else:
            ox = (dw - sw) // 2
        if sh > dh:
            oy = -int((sh - dh) * py)
        else:
            oy = (dh - sh) // 2
        # src 与 dst 的可见交集（src 坐标）
        sx0, sy0 = max(0, -ox), max(0, -oy)
        sx1, sy1 = min(sw, dw - ox), min(sh, dh - oy)
        if sx1 > sx0 and sy1 > sy0:
            dst.paste(src.crop((sx0, sy0, sx1, sy1)), (ox + sx0, oy + sy0))

    def viewer(self, app):
        c = self.c
        img = Image.new("RGB", (W, H), (0, 0, 0))
        self._img = img
        if app.viewer_img is not None:
            thumb = app.viewer_img
            zoom = getattr(app, "viewer_zoom", 1.0) or 1.0
            if zoom > 1.0:
                # 等比例放大：宽高同乘倍率，不拉伸。超出屏幕的方向按 pan 裁剪，
                # 没填满的方向居中留黑边（比如竖图放大时左右会有边）。
                zw, zh = self.zoom_size(thumb.width, thumb.height, zoom)
                big = thumb.resize((zw, zh), Image.BILINEAR)
                px = getattr(app, "viewer_pan_x", 0.5)
                py = getattr(app, "viewer_pan_y", 0.5)
                self._paste_zoom(img, big, px, py)
            else:
                iw, ih = thumb.size
                img.paste(thumb, ((W - iw) // 2, (H - ih) // 2))
        else:
            d = ImageDraw.Draw(img)
            self.t(d, (W / 2, H / 2), app.viewer_status or "加载中…", 12, c["disabled"], "mm")
        d = ImageDraw.Draw(img)
        zoom = getattr(app, "viewer_zoom", 1.0) or 1.0
        if zoom > 1.0:
            self.t(d, (8, 7), "%.1fx" % zoom, 11, c["primary"], "lt", bold=True)
        bar = 20
        shade = Image.new("RGB", (W, bar), (0, 0, 0))
        img.paste(Image.blend(img.crop((0, H - bar, W, H)), shade, 0.55), (0, H - bar))
        d = ImageDraw.Draw(img)
        self.t(d, (10, H - bar / 2), self.fit(app.viewer_name, 11, W - 80), 11, c["text"], "lm")
        self.t(d, (W - 10, H - bar / 2), app.viewer_counter, 11, c["disabled"], "rm")
        return img

    # ---------------------------------------------------------------- 音频

    @staticmethod
    def _mmss(sec):
        sec = max(0, int(sec))
        return "%d:%02d" % (sec // 60, sec % 60)

    def audio(self, app):
        c = self.c
        img, d = self.canvas()
        total = max(1, len(app._audio_list))
        self.frame(d, "正在播放", app.footer_actions(), right="%d/%d" % (app._audio_idx + 1, total))

        # 封面占位（系统没有封面图，用卡片色 + 音符）
        bx, by, bs = 14, BODY_Y + 8, 56
        d.rounded_rectangle([bx, by, bx + bs, by + bs], radius=RADIUS, fill=c["card"])
        self.glyph(d, "music", bx + bs / 2, by + bs / 2, 30, c["primary"])

        tx = bx + bs + 12
        tw = W - tx - 12
        name = app.audio_name
        if self.textlength(name, 14, True) <= tw:
            lines = [name]
        else:
            half = max(1, len(name) // 2)
            cut = name.rfind(" ", 0, half) or half
            lines = [self.fit(name[:cut], 14, tw, True), self.fit(name[cut:].strip(), 14, tw, True)]
        for i, line in enumerate(lines[:2]):
            self.t(d, (tx, by + 1 + i * 18), line, 14, c["text"], "lt", bold=True)

        self.t(d, (tx, by + 39), self.fit(app.audio_album, 11, tw - 44), 11, c["disabled"], "lt")

        if app.media.paused:
            badge = "暂停"
            bw = self.textlength(badge, 10) + 12
            d.rounded_rectangle([W - 12 - bw, by + 37, W - 12, by + 51], radius=3,
                                fill=theme.mix(c["card"], c["warning"], 0.22))
            self.t(d, (W - 12 - bw / 2, by + 44), badge, 10, c["warning"], "mm")

        # 进度条
        x0, x1 = 14, W - 14
        bar_y = BODY_Y + 72
        d.rounded_rectangle([x0, bar_y, x1, bar_y + 5], radius=2, fill=c["track"])
        p = max(0.0, min(1.0, app.media.progress()))
        wpx = int((x1 - x0) * p)
        if wpx > 4:
            d.rounded_rectangle([x0, bar_y, x0 + wpx, bar_y + 5], radius=2, fill=c["primary"])

        self.t(d, (x0, bar_y + 9), self._mmss(app.media.position()), 11, c["disabled"], "lt")
        dur = self._mmss(app.media.duration) if app.media.duration else "--:--"
        self.t(d, (x1, bar_y + 9), dur, 11, c["disabled"], "rt")

        self.toast(d, app.message, app.message_tone)
        return img

    def player_wait(self, app):
        c = self.c
        img, d = self.canvas(bg=(0, 0, 0))
        self.t(d, (W / 2, H / 2), app.player_line or "正在启动播放器…", 12, c["disabled"], "mm")
        return img

    # ---------------------------------------------------------------- 弹窗

    def _dialog_head(self, d, box, title, icon=None, tone="primary"):
        c = self.c
        x0, y0, x1, y1 = box
        x = x0 + 14
        if icon:
            self.glyph(d, icon, x + 8, y0 + 18, 16, c[tone])
            x += 24
        self.t(d, (x, y0 + 18), self.fit(title, 15, x1 - x - 14, True), 15, c["text"], "lm", bold=True)

    def _dialog_foot(self, d, box, text):
        c = self.c
        x0, y0, x1, y1 = box
        self.t(d, (x0 + 14, y1 - 14), self.fit(text, 10, x1 - x0 - 28), 10, c["disabled"], "lm")

    def _buttons(self, d, box, labels, sel, danger_idx=()):
        c = self.c
        x0, y0, x1, y1 = box
        bw, bh, gap = 66, 24, 8
        y = y1 - 30 - bh / 2
        x = x1 - 14
        for i in range(len(labels) - 1, -1, -1):
            on = i == sel
            danger = i in danger_idx
            if on:
                fill = c["error"] if danger else c["primary"]
                txt = c["on_primary"]
                outline = None
            else:
                fill = c["button"]
                txt = c["text"]
                outline = c["border"]
            d.rounded_rectangle([x - bw, y - bh / 2, x, y + bh / 2], radius=4, fill=fill, outline=outline)
            self.t(d, (x - bw / 2, y), labels[i], 12, txt, "mm")
            x -= bw + gap

    def confirm(self, app):
        c = self.c
        img, d = self.canvas(reuse=True)
        self.dim()
        box = self.panel(d)
        danger = any(b in ("删除",) for b in app.dialog_buttons)
        self._dialog_head(d, box, app.dialog_title, "trash" if danger else "info",
                          "error" if danger else "warning")
        y = box[1] + 44
        lines = []
        for line in app.dialog_lines[:2]:
            lines.extend(self._wrap(line, 12, box[2] - box[0] - 28))
        for piece in lines[:3]:
            self.t(d, (box[0] + 14, y), piece, 12, c["text"], "lt")
            y += 17
        idx = max(0, min(len(app.dialog_buttons) - 1, app.dialog_idx))
        self._buttons(d, box, app.dialog_buttons, idx, (1,) if danger else ())
        self._dialog_foot(d, box, "←→ 选择 · Y/N 快选 · Enter 确认")
        return img

    def input_box(self, app):
        c = self.c
        img, d = self.canvas(reuse=True)
        self.dim()
        box = self.panel(d)
        self._dialog_head(d, box, app.dialog_title, "pencil")
        fx0, fx1 = box[0] + 14, box[2] - 14
        fy = box[1] + 40
        d.rounded_rectangle([fx0, fy, fx1, fy + 32], radius=4, fill=c["button"],
                            outline=c["primary"] if app.input_focus else c["border"])
        txt = self.fit(app.input_text or "", 14, fx1 - fx0 - 20)
        self.t(d, (fx0 + 10, fy + 16), txt, 14, c["text"], "lm")
        cx = fx0 + 10 + self.textlength(txt, 14) + 1
        d.line([cx, fy + 8, cx, fy + 24], fill=c["primary"])
        original = getattr(app, "input_original", "")
        if original:
            prefix = "当前  " if getattr(app, "input_back", "") == "smbform" else "原名  "
            self.t(d, (fx0, fy + 40), self.fit(prefix + original, 11, fx1 - fx0), 11,
                   c["disabled"], "lt")
        self._dialog_foot(d, box, "Enter 保存 · Esc 取消")
        return img

    def info(self, app):
        c = self.c
        img, d = self.canvas()
        self.dim()
        box = self.panel(d)
        icon, tone = theme.kind_icon(app.info_kind)
        self._dialog_head(d, box, app.info_title, icon, tone)
        y = box[1] + 44
        for k, v in app.info_rows[:4]:
            self.t(d, (box[0] + 14, y), k, 11, c["disabled"], "lt")
            self.t(d, (box[0] + 52, y - 1), self.fit(v, 12, box[2] - box[0] - 66), 12, c["text"], "lt")
            y += 18
        self._dialog_foot(d, box, "Esc 返回 · 7 下载到本机")
        return img

    def progress(self, app):
        c = self.c
        img, d = self.canvas()
        self.dim()
        box = self.panel(d, w=PANEL_W, h=88)
        x0, y0, x1, y1 = box
        self.t(d, (x0 + 14, y0 + 18), self.fit(app.progress_label, 12, x1 - x0 - 28), 12,
               c["text"], "lm")
        bar_y = y0 + 40
        d.rounded_rectangle([x0 + 14, bar_y, x1 - 14, bar_y + 6], radius=3, fill=c["track"])
        wpx = int((x1 - x0 - 28) * max(0.0, min(1.0, app.progress)))
        if wpx > 4:
            d.rounded_rectangle([x0 + 14, bar_y, x0 + 14 + wpx, bar_y + 6], radius=3, fill=c["primary"])
        self.t(d, (x1 - 14, y1 - 16), "%d%%" % int(app.progress * 100), 11, c["disabled"], "rm")
        return img

    # ---------------------------------------------------------------- 帮助

    def help(self, app):
        c = self.c
        img, d = self.canvas()
        self.frame(d, "按键说明", [("Esc", "返回")])
        rows = [
            ("F / X", "上下·首尾回绕"),
            ("Z / C", "翻页 · 左右"),
            ("Enter", "打开·deb直接装"),
            ("Esc/空格", "返回·长按2秒退出"),
            ("i/o·F/X/Z/C", "看图缩放·移动"),
            ("Tab", "切换存储位置"),
            ("8 菜单", "复制/剪切/粘贴"),
            ("9 / fn+P", "深色 / 浅色"),
        ]
        line_h = 13
        y = BODY_Y + 4
        for k, v in rows:
            self.t(d, (14, y), k, 11, c["primary"], "lt", bold=True)
            self.t(d, (80, y), v, 12, c["text"], "lt")
            y += line_h
        return img

    # ---------------------------------------------------------------- 工具

    def _wrap(self, text, size, maxw):
        """按像素宽度折行（弹窗正文用）。"""
        if not text:
            return [""]
        out = []
        cur = ""
        for ch in text:
            if cur and self.textlength(cur + ch, size) > maxw:
                out.append(cur)
                cur = ch
            else:
                cur += ch
        out.append(cur)
        return out
