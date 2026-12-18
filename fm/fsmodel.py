"""文件模型：扫目录、排序、尺寸格式化、文件类型判定。"""
import os
import re
import shutil

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif", ".heic", ".tif", ".tiff"}
VIDEO_EXT = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".ts", ".flv", ".wmv", ".rmvb", ".mpg", ".mpeg"}
AUDIO_EXT = {".mp3", ".flac", ".m4a", ".aac", ".wav", ".ogg", ".ape", ".wma"}
TEXT_EXT = {".txt", ".md", ".json", ".js", ".ts", ".css", ".html", ".xml", ".yml", ".yaml",
            ".log", ".ini", ".conf", ".py", ".sh", ".bat", ".csv", ".srt", ".ass"}
ARCHIVE_EXT = {".zip", ".rar", ".7z", ".tar", ".gz"}


def _disp_name(name):
    """仅用于显示的友好名称。

    curlftpfs 挂在群晖 FTP 上时，服务端按 GBK 返回文件名，Python 拿到的是
    surrogateescape 字节串（如 '3D\\udcb4\\udcf2ӡ'）。直接用会渲染成方块，
    这里试着按 GBK 还原；还原不了就原样返回。文件系统操作仍然用原始 name。
    """
    if any("\udc80" <= ch <= "\udcff" for ch in name):
        try:
            return name.encode("utf-8", "surrogateescape").decode("gbk")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return name


class Entry:
    __slots__ = ("name", "is_dir", "size", "mtime", "kind", "disp")

    def __init__(self, name, is_dir, size, mtime, kind):
        self.name = name
        self.disp = _disp_name(name)
        self.is_dir = is_dir
        self.size = size
        self.mtime = mtime
        self.kind = kind

    @property
    def size_text(self):
        if self.is_dir:
            return ""
        return human_size(self.size)


def kind_of(name, is_dir=False):
    if is_dir:
        return "dir"
    e = os.path.splitext(name)[1].lower()
    if e in IMAGE_EXT:
        return "image"
    if e in VIDEO_EXT:
        return "video"
    if e in AUDIO_EXT:
        return "audio"
    if e in TEXT_EXT:
        return "text"
    if e in ARCHIVE_EXT:
        return "archive"
    if e == ".pdf":
        return "pdf"
    if e == ".deb":
        return "deb"
    return "file"


def is_deb(name):
    """能不能走「安装到本机」这条链路。"""
    return os.path.splitext(name)[1].lower() == ".deb"


def human_size(n):
    if n < 1024:
        return f"{n}B"
    units = ["K", "M", "G", "T"]
    i = -1
    v = float(n)
    while v >= 1024 and i < len(units) - 1:
        v /= 1024
        i += 1
    return (f"{v:.0f}" if v >= 100 else f"{v:.1f}") + units[i]


def scan(path, ignore=()):
    """返回 (entries, error)。目录不可读时 entries 为空。"""
    out = []
    try:
        with os.scandir(path) as it:
            for d in it:
                if d.name in ignore or d.name.startswith("."):
                    continue
                try:
                    st = d.stat(follow_symlinks=False)
                except OSError:
                    continue
                is_dir = d.is_dir(follow_symlinks=False)
                if not is_dir and not d.is_file(follow_symlinks=False):
                    continue
                out.append(Entry(d.name, is_dir, 0 if is_dir else st.st_size,
                                 st.st_mtime, kind_of(d.name, is_dir)))
    except PermissionError:
        return [], "没有访问权限"
    except FileNotFoundError:
        return [], "目录不存在"
    except OSError as e:
        return [], str(e)
    return out, None


def _nat_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def sort_entries(entries, mode="name", reverse=False):
    if mode == "time":
        key = lambda e: e.mtime
    elif mode == "size":
        key = lambda e: e.size
    else:
        key = lambda e: _nat_key(e.name)
    dirs = sorted([e for e in entries if e.is_dir], key=key, reverse=reverse)
    files = sorted([e for e in entries if not e.is_dir], key=key, reverse=reverse)
    return dirs + files


def unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    n = 1
    while True:
        cand = f"{base} ({n}){ext}"
        if not os.path.exists(cand):
            return cand
        n += 1


def _stream_copy(src, dst, on_bytes=None, chunk=1 << 20):
    """按块复制单个文件；on_bytes(本次字节数) 用于累加型进度。"""
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            buf = fi.read(chunk)
            if not buf:
                break
            fo.write(buf)
            if on_bytes:
                on_bytes(len(buf))
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass


def copy_with_progress(src, dst, on_progress=None, chunk=1 << 20):
    """复制单个文件（带 0..1 进度回调），返回最终路径。"""
    dst = unique_path(dst)
    total = os.path.getsize(src) or 1
    done = 0

    def on_bytes(n):
        nonlocal done
        done += n
        if on_progress:
            on_progress(done / total)

    _stream_copy(src, dst, on_bytes, chunk)
    return dst


def path_size(path):
    """文件或整个目录树的字节总数（用于目录复制的总进度）。"""
    if not os.path.isdir(path) or os.path.islink(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def copy_any(src, dst, on_progress=None, chunk=1 << 20):
    """复制文件或整个目录树到 dst（dst 是最终目标路径，调用方已 unique）。"""
    if not os.path.isdir(src) or os.path.islink(src):
        return copy_with_progress(src, dst, on_progress, chunk)
    total = path_size(src) or 1
    done = 0
    os.makedirs(dst, exist_ok=False)

    def on_bytes(n):
        nonlocal done
        done += n
        if on_progress:
            on_progress(min(1.0, done / total))

    for root, _dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        out_dir = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(out_dir, exist_ok=True)
        for f in files:
            _stream_copy(os.path.join(root, f), os.path.join(out_dir, f),
                         on_bytes, chunk)
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass
    return dst


def move_any(src, dst, on_progress=None):
    """移动文件或目录：同设备 rename 瞬时完成，跨设备回退 复制+删除。"""
    try:
        os.rename(src, dst)
        if on_progress:
            on_progress(1.0)
        return dst
    except OSError:
        pass
    copy_any(src, dst, on_progress)
    remove(src)
    return dst


def remove(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)

    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def format_time(ts):
    import time
    return time.strftime("%m-%d %H:%M", time.localtime(ts))
