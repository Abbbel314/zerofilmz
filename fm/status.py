"""读取机身状态（电量 / WiFi），给标题栏用——与系统内置标题栏一致。

设备上没有对应节点时返回 None，界面就不画那一项（系统也是这么做的）。
"""
import glob
import os
import time

_CACHE = {"at": 0.0, "data": None}
_TTL = 5.0


def _read_battery():
    for d in sorted(glob.glob("/sys/class/power_supply/BAT*")):
        try:
            with open(os.path.join(d, "capacity"), "r") as f:
                pct = int(f.read().strip())
        except (OSError, ValueError):
            continue
        charging = False
        try:
            with open(os.path.join(d, "status"), "r") as f:
                charging = f.read().strip().lower() in ("charging", "full")
        except OSError:
            pass
        return max(0, min(100, pct)), charging
    return None, False


def _read_wifi():
    """返回 None（没连）或 1~3（弱/中/强）。"""
    try:
        with open("/proc/net/wireless", "r") as f:
            lines = f.readlines()[2:]
    except OSError:
        lines = []
    for line in lines:
        if ":" not in line:
            continue
        iface = line.split(":", 1)[0].strip()
        try:
            with open("/sys/class/net/%s/operstate" % iface, "r") as f:
                if f.read().strip() != "up":
                    continue
        except OSError:
            pass
        parts = line.split(":", 1)[1].split()
        try:
            quality = float(parts[1].rstrip("."))       # 0~70 左右
        except (IndexError, ValueError):
            quality = 40.0
        pct = quality / 70.0 * 100.0
        if pct < 35:
            return 1
        if pct < 70:
            return 2
        return 3
    # 有线：/proc/net/wireless 里没有，但网卡 up 也算联网
    for state in glob.glob("/sys/class/net/*/operstate"):
        iface = state.split(os.sep)[-2]
        if iface == "lo":
            continue
        try:
            with open(state, "r") as f:
                if f.read().strip() == "up":
                    return 3
        except OSError:
            continue
    return None


def read(force=False):
    now = time.time()
    if not force and _CACHE["data"] is not None and now - _CACHE["at"] < _TTL:
        return _CACHE["data"]
    battery, charging = _read_battery()
    data = {"battery": battery, "charging": charging, "wifi": _read_wifi()}
    _CACHE.update(at=now, data=data)
    return data
