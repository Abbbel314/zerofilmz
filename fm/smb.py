"""网络连接：SMB / NFS / SFTP / FTP / 群晖DSM / 群晖(WebDAV)，统一挂成本地目录。

设计原则：**不管哪种协议，最后都是一个本地路径**。这样浏览、预览、播放、
下载全都不用改，协议差异只在这一层。

| 类型 | 挂载方式 | 权限 |
|---|---|---|
| smb  | `mount -t cifs`（helper） | root |
| nfs  | `mount -t nfs`（helper） | root |
| sftp | `sshfs`（FUSE） | 普通用户 |
| ftp  | `curlftpfs`（FUSE） | 普通用户 |
| dsm  | `synofuse.py`（FUSE，群晖 DSM 私有 API 直连） | 普通用户 |
| syno | `mount -t davfs`（helper，群晖 WebDAV Server） | root |

root 操作都走 `/usr/sbin/zerofilmz-smb-mount`（sudoers 只放行这一个命令）。
连接配置存 `~/.config/zerofilmz/shares.json`，权限 600。

SFTP 是唯一「协议通用 + 零提权」的选项：走 22 端口、NAS 不用改配置，
也不需要 sudoers 放行任何东西。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

CONF_DIR = os.path.join(os.path.expanduser("~"), ".config", "zerofilmz")
SHARES_FILE = os.path.join(CONF_DIR, "shares.json")

# 改名前叫 cpz-fileman，老用户存的连接不能丢：导入时搬一次
_OLD_CONF_DIR = os.path.join(os.path.expanduser("~"), ".config", "cpz-fileman")


def _migrate_conf():
    if os.path.isdir(CONF_DIR) or not os.path.isdir(_OLD_CONF_DIR):
        return
    try:
        shutil.move(_OLD_CONF_DIR, CONF_DIR)
    except OSError:
        pass          # 搬不动就算了，大不了重新填一次连接


_migrate_conf()

HELPER_CANDIDATES = [
    "/usr/sbin/zerofilmz-smb-mount",
    "/usr/local/sbin/zerofilmz-smb-mount",
    "/opt/zerofilmz/packaging/zerofilmz-smb-mount",
]

# 类型元信息：label 用于界面，hint 是给用户的一句话
TYPE_INFO = {
    "smb":  {"label": "SMB", "hint": "Windows/群晖", "port": 445},
    "nfs":  {"label": "NFS", "hint": "速度最快", "port": 2049},
    "sftp": {"label": "SFTP", "hint": "走 SSH，免 root", "port": 22},
    "ftp":  {"label": "FTP", "hint": "老设备常用", "port": 21},
    "dsm":  {"label": "群晖DSM", "hint": "账号直连", "port": 5001},
    "syno": {"label": "群晖", "hint": "WebDAV", "port": 5005},
}
TYPE_ORDER = ["smb", "nfs", "sftp", "ftp", "dsm", "syno"]

# 每种类型的表单字段（顺序即界面顺序）
_FIELDS = {
    "smb":  [("name", "名称"), ("host", "地址"), ("path", "共享"),
             ("user", "用户"), ("password", "密码")],
    "nfs":  [("name", "名称"), ("host", "地址"), ("path", "导出路径"),
             ("version", "版本")],
    "sftp": [("name", "名称"), ("host", "地址"), ("port", "端口"),
             ("path", "目录"), ("user", "用户"), ("password", "密码")],
    "ftp":  [("name", "名称"), ("host", "地址"), ("port", "端口"),
             ("path", "目录"), ("user", "用户"), ("password", "密码")],
    "dsm":  [("name", "名称"), ("host", "地址"), ("port", "端口"),
             ("path", "目录"), ("user", "用户"), ("password", "密码"),
             ("https", "HTTPS"), ("otp", "验证码")],
    "syno": [("name", "名称"), ("host", "地址"), ("port", "端口"),
             ("path", "目录"), ("user", "用户"), ("password", "密码"),
             ("https", "HTTPS")],
}

# 校验规则。改这里必须同步改 packaging/zerofilmz-smb-mount 里的 valid_*，
# 否则会出现「应用允许、helper 拒绝」。
_RE_HOST = re.compile(r"^[A-Za-z0-9._:-]{1,253}$")
_RE_PATH = re.compile(r"^[A-Za-z0-9._$@ /\\-]{0,200}$")
_RE_USER = re.compile(r"^[A-Za-z0-9._@-]{1,64}$")


# ---------------------------------------------------------------- 组件状态

def helper():
    for p in HELPER_CANDIDATES:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def has_sudo():
    return bool(shutil.which("sudo"))


def fuse_mounter():
    return shutil.which("fusermount3") or shutil.which("fusermount")


def fuse_mounters():
    return [p for p in (shutil.which("fusermount3"), shutil.which("fusermount")) if p]


def curlftpfs():
    return shutil.which("curlftpfs")


def sshfs():
    return shutil.which("sshfs")


def fuse_py():
    """群晖 DSM 挂载桥要 python3-fuse（Debian 包 python3-fuse）。"""
    try:
        import importlib.util
        return importlib.util.find_spec("fuse") is not None
    except Exception:
        return False


def mount_tool(kind):
    """这种类型靠什么挂载（找不到时返回 None）。"""
    if kind == "ftp":
        if not curlftpfs() or not fuse_mounter():
            return None
        return curlftpfs()
    if kind == "sftp":
        if not sshfs() or not fuse_mounter():
            return None
        return sshfs()
    if kind == "dsm":
        if not fuse_py() or not fuse_mounter():
            return None
        return "synofuse"
    return helper() if (helper() and has_sudo()) else None


def available(kind=None):
    if kind:
        return bool(mount_tool(kind))
    return any(mount_tool(k) for k in TYPE_ORDER)


def status_text(kind="smb"):
    if kind == "ftp":
        if not curlftpfs():
            return "缺 curlftpfs（sudo apt install curlftpfs）"
        if not fuse_mounter():
            return "系统不支持 FUSE"
        return ""
    if kind == "sftp":
        if not sshfs():
            return "缺 sshfs（sudo apt install sshfs）"
        if not fuse_mounter():
            return "系统不支持 FUSE"
        return ""
    if kind == "dsm":
        if not fuse_py():
            return "缺 python3-fuse（sudo apt install python3-fuse）"
        if not fuse_mounter():
            return "系统不支持 FUSE"
        return ""
    if not helper():
        return "缺挂载组件（重跑 install.sh）"
    if not has_sudo():
        return "系统没有 sudo"
    return ""


# ---------------------------------------------------------------- 配置读写

def _normalize(s):
    """兼容老配置：share → path，补默认字段。"""
    if "type" not in s:
        s["type"] = "smb"
    if "path" not in s and s.get("share"):
        s["path"] = s.pop("share")
    s.setdefault("path", "")
    s.setdefault("port", 0)
    s.setdefault("version", "3")
    s.setdefault("https", True)
    return s


def load_shares():
    try:
        with open(SHARES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            out = []
            for s in data:
                if isinstance(s, dict) and s.get("host"):
                    out.append(_normalize(s))
            return out
    except (OSError, ValueError):
        pass
    return []


def save_shares(shares):
    os.makedirs(CONF_DIR, exist_ok=True)
    tmp = SHARES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(shares, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SHARES_FILE)
    try:
        os.chmod(SHARES_FILE, 0o600)
    except OSError:
        pass


def new_share(kind="smb"):
    s = {"type": kind, "name": "", "host": "", "path": "", "port": 0,
         "user": "", "password": "", "version": "3", "https": True,
         "mountpoint": ""}
    if kind == "nfs":
        s["path"] = "/"
    return s


def fields_of(share_or_kind):
    kind = share_or_kind if isinstance(share_or_kind, str) else share_or_kind.get("type", "smb")
    return _FIELDS.get(kind, _FIELDS["smb"])


# ---------------------------------------------------------------- 校验

def validate(share):
    kind = share.get("type", "smb")
    if kind not in TYPE_INFO:
        return "未知的连接类型"

    if not share.get("host"):
        return "请填地址"
    if not _RE_HOST.match(share["host"]):
        return "地址只能含字母数字 . _ - :"

    port = share.get("port") or 0
    try:
        port = int(port)
    except (TypeError, ValueError):
        return "端口必须是数字"
    if port and not (1 <= port <= 65535):
        return "端口超出范围"

    path = share.get("path") or ""
    if kind == "nfs":
        if not path:
            return "请填导出路径"
        if not path.startswith("/"):
            return "NFS 路径要以 / 开头"
        if not _RE_PATH.match(path):
            return "路径含非法字符"
        if str(share.get("version") or "3") not in ("3", "4"):
            return "版本只能是 3 或 4"
    elif kind == "smb":
        if not path:
            return "请填共享名"
        if not _RE_PATH.match(path):
            return "共享名含非法字符"
    else:
        if path and not _RE_PATH.match(path):
            return "路径含非法字符"

    if kind in ("smb", "sftp", "ftp", "syno", "dsm"):
        if not share.get("user"):
            return "请填用户名"
        if not _RE_USER.match(share["user"]):
            return "用户名含非法字符"
    return ""


def default_port(kind):
    return TYPE_INFO.get(kind, {}).get("port", 0)


def port_of(share):
    return int(share.get("port") or 0) or default_port(share.get("type", "smb"))


# ---------------------------------------------------------------- 挂载点

def _safe_name(share):
    raw = (share.get("name") or "").strip() or share.get("host", "nas")
    raw = raw.replace("/", "_").replace("\\", "_").replace(":", "_")
    raw = re.sub(r"[\x00-\x1f]", "", raw).strip(" .")
    return raw[:40] or "nas"


def mountpoint_of(share):
    mp = (share.get("mountpoint") or "").strip()
    if mp:
        return os.path.expanduser(mp)
    return os.path.join(os.path.expanduser("~"), "nas", _safe_name(share))


def display_name(share):
    """没起名字时给个短名字。完整地址在列表右侧单独显示，这里别再重复一遍。"""
    name = (share.get("name") or "").strip()
    if name:
        return name
    kind = share.get("type", "smb")
    host = share.get("host", "")
    path = (share.get("path") or "").strip().strip("/")
    if kind == "smb":
        return "//%s/%s" % (host, path) if path else host
    last = path.split("/")[-1] if path else ""
    return last or host or target(share)


def target(share):
    """给界面显示的「实际地址」。"""
    kind = share.get("type", "smb")
    host = share.get("host", "")
    path = (share.get("path") or "").strip()
    port = port_of(share)
    if kind == "smb":
        return "//%s/%s" % (host, path)
    if kind == "nfs":
        return "%s:%s" % (host, path or "/")
    if kind == "sftp":
        return "%s@%s:%s" % (share.get("user", ""), host, path or "/")
    if kind == "ftp":
        return "ftp://%s:%d/%s" % (host, port, path.lstrip("/"))
    scheme = "https" if share.get("https", True) else "http"
    return "%s://%s:%d/%s" % (scheme, host, port, path.lstrip("/"))


def type_label(share):
    return TYPE_INFO.get(share.get("type", "smb"), {}).get("label", "?")


# ---------------------------------------------------------------- 挂载状态

def is_mounted(path):
    if not path or os.name != "posix":
        return False
    real = os.path.realpath(path)
    try:
        with open("/proc/mounts", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and os.path.realpath(parts[1]) == real:
                    return True
    except OSError:
        pass
    return False


# ---------------------------------------------------------------- 挂载动作

def mount(share, timeout=30):
    """挂载，返回 (ok, 提示文字)。"""
    err = validate(share)
    if err:
        return False, err

    kind = share.get("type", "smb")
    mp = mountpoint_of(share)
    try:
        os.makedirs(mp, exist_ok=True)
    except OSError as ex:
        return False, "建不了目录：" + str(ex)[:30]

    if is_mounted(mp):
        umount(share, timeout=timeout)

    if kind == "smb":
        return _mount_smb(share, mp, timeout)
    if kind == "nfs":
        return _mount_nfs(share, mp, timeout)
    if kind == "sftp":
        return _mount_sftp(share, mp, timeout)
    if kind == "ftp":
        return _mount_ftp(share, mp, timeout)
    if kind == "dsm":
        return _mount_dsm(share, mp, timeout)
    if kind == "syno":
        return _mount_webdav(share, mp, timeout)
    return False, "未知类型"


def _run_sudo(h, args, stdin_text=None, timeout=30):
    cmd = ["sudo", "-n", h] + args
    try:
        p = subprocess.run(cmd, input=stdin_text, capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "操作超时"
    except OSError as ex:
        return False, "调用失败：" + str(ex)[:30]

    out = ((p.stdout or "") + (p.stderr or "")).strip()
    if p.returncode == 0 and out.startswith("OK"):
        return True, out[2:].strip()
    if "password is required" in out or "a terminal is required" in out:
        return False, "未授权，请重跑 install.sh"
    msg = out.split("ERR ", 1)[-1] if "ERR " in out else out
    return False, (msg or "挂载失败")[:60]


def _mount_smb(share, mp, timeout):
    h = helper()
    if not h:
        return False, "缺挂载组件，重跑 install.sh"
    ok, msg = _run_sudo(h, ["mount", share["host"], share["path"],
                            share["user"], mp],
                        (share.get("password") or "") + "\n", timeout)
    return (True, "已连接 " + display_name(share)) if ok else (False, msg)


def _mount_nfs(share, mp, timeout):
    h = helper()
    if not h:
        return False, "缺挂载组件，重跑 install.sh"
    ver = str(share.get("version") or "3")
    ok, msg = _run_sudo(h, ["nfs", share["host"], share["path"], mp, ver],
                        None, timeout)
    return (True, "已连接 " + display_name(share)) if ok else (False, msg)


def _mount_ftp(share, mp, timeout):
    """FTP 用 curlftpfs，普通用户就能挂，不需要 sudo。"""
    cf = curlftpfs()
    if not cf:
        return False, "没装 curlftpfs（sudo apt install curlftpfs）"
    if not fuse_mounter():
        return False, "系统不支持 FUSE"

    def _esc(v):
        # curlftpfs 用 URL 传凭据，特殊字符要转义；用户名、密码必须分开转义，
        # 否则用户名和密码之间的 ":" 会被转成 %3A，curl 认成「没有密码」→ 530。
        for a, b in (("%", "%25"), ("@", "%40"), (":", "%3A"), ("/", "%2F"), ("#", "%23")):
            v = v.replace(a, b)
        return v
    user = share.get("user", "")
    pwd = share.get("password") or ""
    cred = _esc(user) + (":" + _esc(pwd) if pwd else "")
    port = port_of(share)
    path = (share.get("path") or "").strip().lstrip("/")
    url = "ftp://%s@%s:%d/%s" % (cred, share["host"], port, path.rstrip("/"))

    # FUSE3 版 curlftpfs 不认 file_mode/dir_mode（报 unknown option `file_mode`），
    # 只保留通用选项；默认权限本身就是 644/755。
    opts = "iocharset=utf8,uid=%d,gid=%d,connect_timeout=15" % (os.getuid(), os.getgid())
    try:
        p = subprocess.run([cf, "-o", opts, url, mp],
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "连接超时"
    except OSError as ex:
        return False, "调用失败：" + str(ex)[:30]

    if p.returncode == 0 and is_mounted(mp):
        return True, "已连接 " + display_name(share)
    msg = ((p.stderr or "") + (p.stdout or "")).strip().replace("\n", " ")
    return False, (msg or "FTP 连接失败")[:60]


def _mount_sftp(share, mp, timeout):
    """SFTP 走 sshfs：纯用户态 FUSE，不用 sudo，也不用往 sudoers 里加东西。

    四个坑都踩过，对应选项别删：
      1. 密码走 -o password_stdin 从 stdin 送，不进命令行（否则 ps 一眼看到）
      2. accept-new：首次连未知主机自动收指纹，否则卡在 yes/no 提问上
         —— 纯键盘 UI 没有终端，卡住就是整屏假死
      3. reconnect + ServerAlive*：NAS 休眠或 WiFi 抖一下，没有它会变成
         D 状态僵尸进程，连 fusermount -u 都摘不掉，只能重启
      4. 卸载用 fusermount3，不行再 -z 懒卸载（见 _fuse_umount）
    """
    sh = sshfs()
    if not sh:
        return False, "没装 sshfs（sudo apt install sshfs）"
    if not fuse_mounter():
        return False, "系统不支持 FUSE"

    user = share.get("user", "")
    pwd = share.get("password") or ""
    path = (share.get("path") or "").strip()
    if not path.startswith("/"):
        path = "/" + path                    # sshfs 只认绝对路径

    known = os.path.join(os.path.expanduser("~"), ".ssh", "known_hosts")
    try:
        os.makedirs(os.path.dirname(known), exist_ok=True)
        if not os.path.exists(known):
            open(known, "a").close()         # accept-new 得能写这个文件
    except OSError:
        pass

    opts = [
        "uid=%d" % os.getuid(),
        "gid=%d" % os.getgid(),
        "file_mode=0644", "dir_mode=0755",
        "reconnect",                          # 断线自动重连
        "ServerAliveInterval=15",
        "ServerAliveCountMax=3",
        "StrictHostKeyChecking=accept-new",   # 首次自动接受指纹
        "UserKnownHostsFile=" + known,
        "ConnectTimeout=15",
        "dir_cache=yes",                      # 目录列表缓存，翻目录别每次都往网络上问
        "Compression=no",                     # 都是媒体大文件，压缩纯烧 CPU
    ]
    args = [sh, "-p", str(port_of(share))]
    if pwd:
        opts.append("password_stdin")
        opts.append("PreferredAuthentications=password,keyboard-interactive")
    else:
        opts.append("BatchMode=yes")          # 没填密码就走密钥，别停在提示上
    args += ["-o", ",".join(opts), "%s@%s:%s" % (user, share["host"], path), mp]

    try:
        p = subprocess.run(args, input=(pwd + "\n") if pwd else "",
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        _fuse_umount(mp, 5)                   # 超时也可能已经挂上了，清残骸
        return False, "连接超时"
    except OSError as ex:
        return False, "调用失败：" + str(ex)[:30]

    if p.returncode == 0 and is_mounted(mp):
        return True, "已连接 " + display_name(share)

    msg = ((p.stderr or "") + (p.stdout or "")).strip().replace("\n", " ")
    low = msg.lower()
    if "permission denied" in low and "publickey" in low:
        return False, "密码认证被拒（检查账号密码）"
    if "host key verification failed" in low:
        return False, "主机指纹不符（清 ~/.ssh/known_hosts 对应行）"
    if "no such file" in low or "not found" in low:
        return False, "目录不存在（路径要写绝对路径）"
    return False, (msg or "SFTP 连接失败")[:60]


def _mount_dsm(share, mp, timeout):
    """群晖 DSM 私有 API（Filebar 的 Synology 同款）→ 用户态 FUSE 桥。"""
    if not fuse_py():
        return False, "缺 python3-fuse（sudo apt install python3-fuse）"
    if not fuse_mounter():
        return False, "系统不支持 FUSE"
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "synofuse.py")
    if not os.path.isfile(script):
        return False, "缺 synofuse.py（重装应用）"
    try:
        os.makedirs(CONF_DIR, exist_ok=True)
    except OSError:
        pass
    tag = _safe_name(share) or "dsm"
    cfg = os.path.join(CONF_DIR, ".dsm-%s.json" % tag)
    status = cfg + ".status"
    log = os.path.join(CONF_DIR, "dsm.log")
    try:
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump(share, f, ensure_ascii=False)
        os.chmod(cfg, 0o600)
        if os.path.exists(status):
            os.remove(status)
    except OSError as ex:
        return False, "写配置失败：" + str(ex)[:30]

    py = shutil.which("python3") or sys.executable
    logf = open(log, "a", encoding="utf-8", errors="replace")
    try:
        proc = subprocess.Popen([py, script, mp, cfg, status],
                                stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                                start_new_session=True)
    except OSError as ex:
        logf.close()
        return False, "启动失败：" + str(ex)[:30]

    deadline = time.monotonic() + max(8, timeout)
    result = None
    while time.monotonic() < deadline:
        st = None
        try:
            with open(status, "r", encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = None
        if st is not None:
            if st.get("ok"):
                if is_mounted(mp):
                    did = st.get("did") or ""
                    if did:
                        share["device_id"] = did
                    share["otp"] = ""
                    result = (True, "已连接 " + display_name(share))
                    break
            else:
                result = (False, (st.get("error") or "连接失败")[:80])
                break
        if proc.poll() is not None:
            break
        time.sleep(0.2)

    try:
        logf.close()
    except OSError:
        pass
    try:
        os.remove(cfg)
        os.remove(status)
    except OSError:
        pass

    if result is not None:
        if not result[0] and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        return result
    if is_mounted(mp):
        return True, "已连接 " + display_name(share)
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        pass
    tail = ""
    try:
        with open(log, "r", encoding="utf-8", errors="replace") as f:
            lines = [l.strip() for l in f.read().splitlines() if l.strip()]
        if lines:
            tail = lines[-1]
    except OSError:
        pass
    return False, (tail or "连接超时")[:80]


def _mount_webdav(share, mp, timeout):
    h = helper()
    if not h:
        return False, "缺挂载组件，重跑 install.sh"
    scheme = "https" if share.get("https", True) else "http"
    path = (share.get("path") or "").strip()
    url = "%s://%s:%d/%s" % (scheme, share["host"], port_of(share), path.lstrip("/"))
    ok, msg = _run_sudo(h, ["webdav", url, mp, share.get("user", "")],
                        (share.get("password") or "") + "\n", timeout)
    return (True, "已连接 " + display_name(share)) if ok else (False, msg)


def umount(share, timeout=20):
    kind = share.get("type", "smb")
    mp = mountpoint_of(share)
    if not is_mounted(mp):
        return True, "本来就是断开的"

    if kind in ("ftp", "sftp", "dsm"):
        return _fuse_umount(mp, timeout)

    h = helper()
    if not h:
        return False, "缺少挂载组件"
    ok, msg = _run_sudo(h, ["umount", mp], None, timeout)
    return (True, "已断开") if ok else (False, msg)


def _fuse_umount(mp, timeout=20):
    """卸 FUSE 挂载点：先规矩卸，不行再 -z 懒卸载（僵尸进程也能摘掉）。"""
    tools = fuse_mounters()
    if not tools:
        return False, "没有 fusermount"
    msg = "卸载失败"
    for fm in tools:              # fuse3 与 fuse2 的卸载器都试一遍
        for lazy in (False, True):
            cmd = [fm, "-u"] + (["-z"] if lazy else []) + [mp]
            try:
                p = subprocess.run(cmd, capture_output=True, text=True,
                                   timeout=timeout)
            except (subprocess.TimeoutExpired, OSError) as ex:
                msg = str(ex)[:30]
                continue
            if p.returncode == 0 or not is_mounted(mp):
                if lazy:
                    _reap_fuse(mp)
                return True, "已断开"
            msg = ((p.stderr or "") + (p.stdout or "")).strip() or msg
    return False, msg[:60]


def _reap_fuse(mp):
    """懒卸载后 sshfs/curlftpfs 可能还卡在 D 状态，尽力清掉，失败就算了。"""
    pat = r"(sshfs|curlftpfs|synofuse\.py).*%s" % re.escape(mp)
    try:
        subprocess.run(["pkill", "-f", pat], capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass
