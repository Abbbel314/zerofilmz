"""键盘输入：读 evdev（设备）或脚本回放（电脑预览）。"""
import glob
import os
import select
import struct
import time

# 长按退出：按住 ESC 2 秒直接退出（界面会显示倒计时提醒）
HOLD_KEYS = {"esc": 2.0}

# Linux input-event-codes
CODES = {
    "esc": 1, "enter": 28, "tab": 15, "backspace": 14, "space": 57,
    "up": 103, "down": 108, "left": 105, "right": 106,
    "home": 102, "end": 107, "pageup": 104, "pagedown": 109, "delete": 111,
    "leftshift": 42, "rightshift": 54, "leftctrl": 29, "leftalt": 56,
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63,
    "f6": 64, "f7": 65, "f8": 66, "f9": 67, "f10": 68, "f11": 87, "f12": 88,
}

# 字母/数字/符号 → (unshifted, shifted)
CHARS = {}
for i, ch in enumerate("1234567890"):
    CHARS[2 + i] = (ch, "!@#$%^&*()"[i])
for i, ch in enumerate("qwertyuiop"):
    CHARS[16 + i] = (ch, ch.upper())
for i, ch in enumerate("asdfghjkl"):
    CHARS[30 + i] = (ch, ch.upper())
for i, ch in enumerate("zxcvbnm"):
    CHARS[44 + i] = (ch, ch.upper())
CHARS.update({
    12: ("-", "_"), 13: ("=", "+"),
})

# 机身键盘的 Sym 层（蓝色符号）：驱动把每个符号借用了别的键码发出来，
# 表与 PocketRF/platform/cp0_keymap.h 的 cp0_keymap_sym_char 一致。
# 这些键码在机身键盘上只可能来自 Sym 组合（普通 USB 键盘上才是字面的
# [ ] ; ' 等，本应用只面向机身键盘），所以直接按符号解释。
SYM_CHARS = {
    26: "!",              # Sym+1
    27: "@",              # Sym+2
    39: "#",              # Sym+3
    40: "$",              # Sym+4
    41: "%",              # Sym+5
    43: "^",              # Sym+6
    51: "&",              # Sym+7
    52: "*",              # Sym+8
    53: "(",              # Sym+9
    94: ")",              # Sym+0
    55: "~",              # Sym+Q
    69: "`",              # Sym+W
    70: "_",              # Sym+E
    71: "-",              # Sym+R
    72: "+",              # Sym+T
    73: "=",              # Sym+Y
    74: "[",              # Sym+U
    75: "]",              # Sym+I
    76: "{",              # Sym+O
    77: "}",              # Sym+P
    79: ";",              # Sym+A
    80: ":",              # Sym+S
    81: "'",              # Sym+D
    82: '"',              # Sym+G
    83: "<",              # Sym+H
    85: ">",              # Sym+J
    86: "\\",             # Sym+K
    89: "|",              # Sym+L
    90: ",",              # Sym+V
    91: ".",              # Sym+B
    92: "/",              # Sym+N
    93: "?",              # Sym+M
}

CODE_TO_NAME = {v: k for k, v in CODES.items()}
EV_KEY = 1
EVENT_SIZE = struct.calcsize("llHHi")


def _find_device(explicit):
    if explicit and os.path.exists(explicit):
        return explicit
    for pat in ("/dev/input/by-path/*i2c-event", "/dev/input/by-path/*-event",
                "/dev/input/event*"):
        for p in sorted(glob.glob(pat)):
            if "kbd" in p or "i2c" in p:
                return p
    return None


class EvdevReader:
    """阻塞式读键盘，返回逻辑按键名列表。"""

    def __init__(self, path=""):
        self.path = _find_device(path)
        self.fd = None
        if self.path:
            try:
                self.fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as e:
                print("[warn] 打不开键盘设备 %s: %s" % (self.path, e))
        if self.fd is None:
            print("[warn] 未找到键盘设备，将只显示界面（可用 --repl 模式在终端输入）")
        self.shift = False
        self._held = {}          # 逻辑键名 → 按下时刻（只跟踪需要长按的键）

    def hold_progress(self):
        """当前正在长按的键返回 (已按秒数, 总秒数)，没有则 None（给倒计时用）。"""
        if not self._held:
            return None
        name, started = next(iter(self._held.items()))
        return time.monotonic() - started, HOLD_KEYS[name]

    def _due_holds(self):
        """长按照时到就直接吐出 xxx_hold，不等用户松手。"""
        now = time.monotonic()
        out = []
        for name, started in list(self._held.items()):
            if now - started >= HOLD_KEYS[name]:
                del self._held[name]
                out.append(name + "_hold")
        return out

    def read(self, timeout=0.2):
        if self.fd is None:
            time.sleep(timeout)
            return []
        out = self._due_holds()
        try:
            r, _, _ = select.select([self.fd], [], [], timeout)
        except OSError:
            return out
        if not r:
            return out
        try:
            data = os.read(self.fd, EVENT_SIZE * 64)
        except OSError:
            return out
        for i in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
            _, _, typ, code, value = struct.unpack_from("llHHi", data, i)
            if typ != EV_KEY:
                continue
            name = CODE_TO_NAME.get(code)

            # Shift 必须同时跟踪按下(1)和松开(0)（自动重复=2 保持原状），
            # 以前写在 value != 1 过滤之后，松开事件被丢掉，上档符号/大写会卡住。
            if name in ("leftshift", "rightshift"):
                if value != 2:
                    self.shift = value == 1
                continue

            # ESC 改为「松手才发普通 esc」，按住 2 秒则立即发 esc_hold 退出。
            # 这样长按不会先触发一次「返回」再退出。
            if name in HOLD_KEYS:
                if value == 1 and name not in self._held:
                    self._held[name] = time.monotonic()
                elif value == 0 and name in self._held:
                    started = self._held.pop(name)
                    out.append(name + "_hold" if time.monotonic() - started >= HOLD_KEYS[name]
                               else name)
                continue

            if value != 1:                 # 普通键只认按下，松开/自动重复都忽略
                continue
            if name:
                out.append(name)
            elif code in SYM_CHARS:        # 机身键盘 Sym 层符号
                out.append(SYM_CHARS[code])
            elif code in CHARS:
                ch = CHARS[code][1 if self.shift else 0]
                out.append(ch)
        return out

    def close(self):
        if self.fd is not None:
            os.close(self.fd)


class ScriptedReader:
    """预览用：按脚本依次吐出按键。"""

    def __init__(self, keys):
        self.keys = list(keys)

    def read(self, timeout=0):
        if not self.keys:
            return []
        k = self.keys.pop(0)
        return k.split("+") if "+" in k else [k]

    def close(self):
        pass
