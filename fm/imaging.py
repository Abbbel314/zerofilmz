"""图片预览加速：按屏幕尺寸降采样解码 + 磁盘缩略图缓存。

设备屏幕只有 320×170，看照片没必要把 4000×3000 的原图整张解出来。
- JPEG 用 PIL 的 draft() 直接按 1/2、1/4、1/8 跳像素解码，CPU/内存省一个量级
- 缩略图落盘缓存（~/.cache/zerofilmz/thumbs），第二次看同一张秒开
- 群晖挂载点里的照片优先走 DSM 的缩略图接口（服务器生成，不用拉原图）
"""
import hashlib
import os
import struct

from PIL import Image, ImageOps

CACHE_DIR = os.path.join(os.path.expanduser("~"), ".cache", "zerofilmz", "thumbs")
CACHE_MAX = 500          # 缓存文件上限，超了清掉最旧的一半


def _cache_file(key):
    return os.path.join(CACHE_DIR, key + ".raw")


def cache_key(path, st=None):
    """路径 + 大小 + mtime 做 key：同名文件被替换后缓存自动失效。"""
    if st is None:
        st = os.stat(path)
    mtime = getattr(st, "st_mtime_ns", None)
    if mtime is None:
        mtime = int(st.st_mtime * 1e9)
    raw = "%s|%d|%d" % (os.path.abspath(path), int(st.st_size), int(mtime))
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:24]


def _read_cache(key):
    try:
        with open(_cache_file(key), "rb") as f:
            raw = f.read()
        if len(raw) < 8:
            return None
        w, h = struct.unpack("<II", raw[:8])
        if w <= 0 or h <= 0 or w > 4096 or h > 4096 or len(raw) != 8 + w * h * 3:
            return None
        return Image.frombytes("RGB", (w, h), raw[8:])
    except Exception:
        return None


def _write_cache(key, im):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        dst = _cache_file(key)
        tmp = dst + ".%d.tmp" % os.getpid()
        with open(tmp, "wb") as f:
            f.write(struct.pack("<II", im.width, im.height))
            f.write(im.tobytes())
        os.replace(tmp, dst)
        _prune_cache()
    except Exception:
        pass


def _prune_cache():
    try:
        names = [n for n in os.listdir(CACHE_DIR) if n.endswith(".raw")]
        if len(names) <= CACHE_MAX:
            return
        files = []
        for n in names:
            p = os.path.join(CACHE_DIR, n)
            try:
                files.append((os.path.getmtime(p), p))
            except OSError:
                pass
        files.sort()
        for _, p in files[:len(files) // 2]:
            try:
                os.remove(p)
            except OSError:
                pass
    except OSError:
        pass


def load_thumb(path, size):
    """把图片解码成不超过 size 的缩略图（RGB），优先读磁盘缓存。"""
    size = (max(1, int(size[0])), max(1, int(size[1])))
    key = None
    try:
        key = cache_key(path)
        hit = _read_cache(key)
        if hit is not None:
            return hit
    except OSError:
        key = None

    with Image.open(path) as im:
        try:
            im.draft("RGB", size)       # JPEG 直接降采样解码，跳过大部分像素
        except Exception:
            pass
        # 手机竖拍照片靠 EXIF Orientation 记录方向；没有旋转标记时别 copy（会触发整图解码）
        try:
            exif = im.getexif()
            orient = exif.get(0x0112) if exif else None
        except Exception:
            orient = None
        if orient and orient != 1:
            try:
                im = ImageOps.exif_transpose(im)
            except Exception:
                pass
        im = im.convert("RGB")
        im.thumbnail(size, Image.BILINEAR)  # 320 屏用 BILINEAR 足够，比 LANCZOS 快得多
        out = im.copy()

    if key:
        _write_cache(key, out)
    return out


def store_thumb(path, im):
    """把外部拿到的缩略图（如群晖服务器生成的）写入本地缓存。"""
    try:
        st = os.stat(path)
    except OSError:
        return
    try:
        if im.mode != "RGB":
            im = im.convert("RGB")
        _write_cache(cache_key(path, st), im)
    except Exception:
        pass
