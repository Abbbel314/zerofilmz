"""视觉规范：与 CardputerZero 系统内置界面保持一致。

数值全部来自官方 Template：
  src/view/ui_const.h   —— Naive UI 色彩 token、图标码位
  src/view/theme.cpp    —— 深浅两套配色
  src/view/widgets/*    —— 标题栏/导航栏 30px、面板 292×146、圆角 6、图标 16/22px

改配色只改这里，界面代码不用动。

设备上还有一份跨应用共享的「机器主题」（~/.config/cpz/theme.conf），
四个应用启动时都读它；应用配置里 appearance 写 auto 就跟随机器。
详见 docs/机器主题-统一配色.md。
"""
import os

W, H = 320, 170

TITLE_H = 30                 # 标题栏高度（kTitleBarHeight）
NAV_H = 30                   # 导航栏高度（kNavBarHeight）
BODY_Y = TITLE_H
BODY_H = H - TITLE_H - NAV_H  # 110
ROW = 22                     # 列表行高（22×5 = 110）
ROWS = BODY_H // ROW

# 底部五个动作正对机身 4~8 键，官方给定的中心 x 坐标
NAV_KEY_X = (49, 105, 161, 217, 273)

PANEL_W, PANEL_H = 292, 146  # 系统弹窗尺寸（help_popup）
RADIUS = 6                   # 系统面板圆角

# ------------------------------------------------------------------ 色彩

# Naive UI 通用色 token，与 ui_const.h 完全一致
TOKENS = {
    "dark": {
        "body": "101014", "card": "18181c", "action": "0f0f0f", "button": "141414",
        "border": "3d3d3d", "text": "e6e6e6", "disabled": "616161",
        "primary": "63e2b7", "info": "70c0e8", "success": "63e2b7",
        "warning": "f2c97d", "error": "e88080",
    },
    "light": {
        "body": "ffffff", "card": "ffffff", "action": "fafafc", "button": "f5f5f5",
        "border": "e0e0e6", "text": "1f2225", "disabled": "c2c2c2",
        "primary": "18a058", "info": "2080f0", "success": "18a058",
        "warning": "f0a020", "error": "d03050",
    },
}


def rgb(hexstr):
    s = hexstr.lstrip("#")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))


def mix(a, b, t):
    """按比例混合两个颜色（t=0 全 a，t=1 全 b）。"""
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def _luma(c):
    """相对亮度（WCAG），用来判断主色上该配深字还是白字。"""
    def lin(v):
        v = v / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2])


def _hex_ok(s):
    s = (s or "").strip().lstrip("#")
    return len(s) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in s)


def resolve(appearance="dark", overrides=None, accent=None):
    """返回渲染用的颜色表（已经是 RGB 元组）。

    accent：界面主色；给了就整个应用（选中态、图标、实心按钮）跟着变。
    """
    tokens = dict(TOKENS.get(appearance) or TOKENS["dark"])
    extra = dict(overrides or {})
    if accent and _hex_ok(accent):
        extra.setdefault("primary", accent)
    for k, v in extra.items():
        if v:
            tokens[k] = v
    c = {k: rgb(v) for k, v in tokens.items()}
    # 选中态：主色低透明度压在背景上，和 Naive UI 的 selected 观感一致
    c["sel"] = mix(c["body"], c["primary"], 0.20)
    c["sel_row"] = mix(c["card"], c["primary"], 0.20)
    c["shadow"] = mix(c["body"], (0, 0, 0), 0.45)
    # 深色底用深压暗，浅色底用浅压暗（不然弹窗底衬会糊成一片黑）
    c["scrim"] = mix(c["body"], (0, 0, 0), 0.55 if appearance != "light" else 0.30)
    c["track"] = mix(c["button"], c["border"], 0.35)
    # 主色/错误色实心按钮上的文字按**主色亮度**决定（原来按深浅主题定，
    # 换了个深色主色配浅色主题就会糊掉）
    c["on_primary"] = (10, 12, 14) if _luma(c["primary"]) > 0.55 else (255, 255, 255)
    return c


# ------------------------------------------------------- 机器主题（跨应用共享）

# 设备上所有 Zero* 应用共用一份主题：改一处，四个应用一起跟随。
# 查找顺序：环境变量 CPZ_THEME → ~/.config/cpz/theme.conf → /etc/cpz/theme.conf
# 文件格式（INI）：
#     [theme]
#     appearance = dark        # dark / light / auto
#     accent     = #63e2b7     # 主色
#     primary    =             # 也能逐项覆盖 Naive UI token，留空=不覆盖
MACHINE_PATHS = ("~/.config/cpz/theme.conf", "/etc/cpz/theme.conf")

_OVERRIDABLE = tuple(TOKENS["dark"].keys())


def _read_ini(path):
    """极简 INI：只认 [section] 和 key = value，行首 # / ; 才是注释。

    不能把行内 # 当注释 —— 颜色值本身就是 #rrggbb。
    """
    data, section = {}, ""
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line[0] in "#;":
                continue
            if line[0] == "[" and line[-1] == "]":
                section = line[1:-1].strip().lower()
                continue
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip().lower(), v.strip()
            if len(v) >= 2 and v[0] in "\"'" and v[-1] == v[0]:
                v = v[1:-1].strip()
            data[(section, k)] = v
    return data


def machine_theme(paths=None, env=None):
    """读取机器主题，返回 {"appearance": str, "colors": dict, "source": str}。

    没有可用配置时回到内置深色色板；source 为空表示用的是内置色板。
    """
    env = os.environ if env is None else env
    order = ([env["CPZ_THEME"]] if env.get("CPZ_THEME") else []) + list(paths or MACHINE_PATHS)
    for p in order:
        p = os.path.expanduser(p)
        if not os.path.isfile(p):
            continue
        try:
            data = _read_ini(p)
        except OSError:
            continue
        colors = {k: v for (s, k), v in data.items()
                  if s == "theme" and k in _OVERRIDABLE and _hex_ok(v)}
        accent = data.get(("theme", "accent"), "")
        if _hex_ok(accent):
            colors.setdefault("primary", accent)
        want = data.get(("theme", "appearance"), "auto").strip().lower()
        if want not in TOKENS:          # auto / 写错的值
            want = (env.get("CPZ_APPEARANCE") or "dark").strip().lower()
        return {"appearance": want if want in TOKENS else "dark",
                "colors": colors, "source": p}

    want = (env.get("CPZ_APPEARANCE") or "dark").strip().lower()
    return {"appearance": want if want in TOKENS else "dark", "colors": {}, "source": ""}


def resolve_machine(cfg, paths=None, env=None):
    """按「应用配置 → 机器主题」定最终配色。

    应用配置 appearance 为 auto（默认）时跟随机器；写死 dark / light 则单独固定。
    返回 (颜色表, 实际外观, 主题来源)。
    """
    m = machine_theme(paths, env)
    want = str(cfg.get("appearance") or "auto").strip().lower()
    appearance = m["appearance"] if want == "auto" else want
    if appearance not in TOKENS:
        appearance = "dark"
    accent = (cfg.get("accent") or "").strip() or None
    return resolve(appearance, m["colors"], accent), appearance, m["source"]


# ------------------------------------------------------------------ 图标

# Phosphor-Fill 码位（与 ui_const.h 同名同值）
ICON = {
    "folder": "e24a", "folder-open": "e256", "folder-plus": "e25e",
    "image": "e2ca", "film-strip": "e792", "music": "e340", "music-notes": "e340",
    "file-text": "e23a", "file-zip": "e958", "file-pdf": "e702", "file": "e230",
    "download": "e20c", "eye": "e220", "trash": "e4a6", "pencil": "e3b4",
    "copy": "e1ca", "scissors": "e3e4", "clipboard": "e196",
    "plus": "e3d4", "sort": "e444", "refresh": "e094", "hard-drive": "e29e",
    "play": "e3d0", "pause": "e39e", "stop": "e46c",
    "caret-right": "e13a", "caret-down": "e136", "caret-up": "e13c",
    "info": "e2ce", "warning": "e4e0", "check": "e182", "x": "e4f6",
    "list": "e2f0", "gear": "e272", "house": "e2c2",
    # 状态栏（titlebar.cpp 用的就是这几个）
    "wifi-none": "e4f0", "wifi-low": "e4ec", "wifi-medium": "e4ee", "wifi-high": "e4ea",
    "bat-full": "e7c4", "bat-high": "e7c2", "bat-medium": "e7c0",
    "bat-low": "e7be", "bat-empty": "e7c6", "bat-charging": "e0bc",
}


def glyph(name):
    return chr(int(ICON[name], 16))


# 文件类型 → (图标, 颜色 token)
KIND = {
    "dir": ("folder", "primary"),
    "image": ("image", "info"),
    "video": ("film-strip", "warning"),
    "audio": ("music", "primary"),
    "text": ("file-text", "text"),
    "archive": ("file-zip", "warning"),
    "pdf": ("file-pdf", "error"),
    "deb": ("file-zip", "primary"),
    "file": ("file", "disabled"),
}


def kind_icon(kind):
    return KIND.get(kind, KIND["file"])


# 菜单项 → 图标
MENU_ICON = {
    "回到主页": "house",
    "打开": "folder-open", "预览": "eye", "下载到本机": "download",
    "安装到本机": "plus",
    "复制": "copy", "剪切": "scissors", "粘贴": "clipboard",
    "新建文件夹": "folder-plus", "重命名": "pencil", "删除": "trash",
    "排序": "sort", "刷新": "refresh", "切换存储位置": "hard-drive",
    "正在播放": "music", "网络共享": "wifi-high",
}


def menu_icon(label):
    return MENU_ICON.get(label, "caret-right")


def wifi_glyph(level):
    """level: None 未连接；0~3 信号强弱（对应 titlebar.cpp 的分档）。"""
    if level is None:
        return "wifi-none"
    return ("wifi-low", "wifi-medium", "wifi-high")[max(0, min(2, level - 1))] if level else "wifi-low"


def battery_glyph(percent, charging=False):
    if charging:
        return "bat-charging"
    if percent is None:
        return "bat-empty"
    if percent >= 95:
        return "bat-full"
    if percent >= 70:
        return "bat-high"
    if percent >= 35:
        return "bat-medium"
    if percent >= 10:
        return "bat-low"
    return "bat-empty"
