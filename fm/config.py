"""配置加载：config.json + 默认值。"""
import json
import os

# 主题机制改版号：老配置（没有这个键）里的 appearance 是写死的默认值，
# 不能当成用户的选择，load 时会按「跟随机器主题」处理。
THEME_VERSION = 2

# 用户级配置：设备上包目录 /opt/zerofilmz 属于 root，应用写不进去，
# 所以界面里切外观只往这儿写（也只写外观这几项，不覆盖整份配置）。
USER_CONFIG = "~/.config/zerofilmz/config.json"


def user_config_path():
    return os.path.expanduser(os.environ.get("ZEROFILMZ_USER_CONFIG") or USER_CONFIG)


def save_appearance(value, path=None):
    """把外观选择落到用户配置，返回写入路径。"""
    p = os.path.expanduser(path or user_config_path())
    data = {}
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    if not isinstance(data, dict):
        data = {}
    data["appearance"] = value
    data["theme_version"] = THEME_VERSION
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return p


DEFAULTS = {
    "roots": [
        {"name": "abbbel", "path": "/home/abbbel"},
        {"name": "视频", "path": "~/nas/video"},
        {"name": "照片", "path": "~/nas/pictures"},
        {"name": "音乐", "path": "~/nas/music"},
        {"name": "本机", "path": "~"},
    ],
    "font": "",
    "font_bold": "",
    "icon_font": "",              # 默认用包内 assets/fonts/Phosphor-Fill.ttf
    "appearance": "auto",         # auto=跟随机器主题；也可写死 dark / light
    "accent": "",                 # 留空=用机器主题主色（~/.config/cpz/theme.conf）
    "theme_version": 2,
    "download_dir": "~/Downloads",
    "player": "",
    "audio_volume": 60,
    "audio_mute": False,
    # 播放器路径：留空自动找（PATH → 项目 tools 目录）
    "mpv_path": "",
    "ffplay_path": "",
    "ffprobe_path": "",
    "fb": {"dev": "/dev/fb0", "bits": 0, "byteorder": "bgra"},
    "keyboard": "/dev/input/by-path/platform-3f804000.i2c-event",
    "ignore": ["@eaDir", "#recycle", "#recycle-from-app", "$RECYCLE.BIN",
               "System Volume Information", ".DS_Store", "Thumbs.db", "desktop.ini"],
}

FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansSC-Regular.otf",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
]

BOLD_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansSC-Medium.otf",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
]


def _first(cfg, key, candidates):
    p = cfg.get(key)
    if p and os.path.exists(os.path.expanduser(p)):
        return os.path.expanduser(p)
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def find_font(cfg):
    return _first(cfg, "font", FONT_CANDIDATES)


def find_bold_font(cfg):
    return _first(cfg, "font_bold", BOLD_CANDIDATES) or find_font(cfg)


def find_icon_font(cfg):
    here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "assets", "fonts", "Phosphor-Fill.ttf")
    p = cfg.get("icon_font")
    if p and os.path.exists(os.path.expanduser(p)):
        return os.path.expanduser(p)
    for c in (here, "/usr/share/APPLaunch/share/font/Phosphor-Fill.ttf"):
        if os.path.exists(c):
            return c
    return None


def load(path=None):
    """读取配置；不存在时返回默认值。"""
    cfg = json.loads(json.dumps(DEFAULTS))
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for p in [path, os.path.join(here, "config.json")]:
        if p and os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    user = json.load(f)
                _merge(cfg, user)
            except Exception as e:  # 配置坏了不要让应用起不来
                print("[warn] 读取 config.json 失败:", e)
            break
    # 用户级配置只用来覆盖少数几项（外观就是其中之一）；显式 --config 时忽略
    up = user_config_path()
    if not path and os.path.exists(up):
        try:
            with open(up, "r", encoding="utf-8") as f:
                _merge(cfg, json.load(f))
        except Exception as e:
            print("[warn] 读取用户配置 %s 失败: %s" % (up, e))
    # 旧配置里的 appearance 是当年写死的默认值，不能当成用户的选择：
    # 没带 theme_version 的老配置一律按「跟随机器主题」处理。
    if cfg.get("theme_version", 0) < THEME_VERSION:
        cfg["appearance"] = "auto"
        cfg["theme_version"] = THEME_VERSION
    cfg["_font_path"] = find_font(cfg)
    cfg["_bold_path"] = find_bold_font(cfg)
    cfg["_icon_path"] = find_icon_font(cfg)
    return cfg


def _merge(base, extra):
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
