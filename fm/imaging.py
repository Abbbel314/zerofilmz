"""图片预览加速：快速预览 + 按屏幕尺寸降采样解码 + 磁盘缩略图缓存。

设备屏幕只有 320×170，看照片没必要把 4000×3000 的原图整张解出来。
- 磁盘缓存（~/.cache/zerofilmz/thumbs/*.jpg）：第二次看同一张秒开，空间也省
- 首次打开：JPEG 内嵌的 EXIF 缩略图（在文件头几十 KB 里）先垫一张低清预览，
  后台再解码清晰版换上去，网络共享上不用等原图拉完才见到画面
- 清晰版解码：JPEG 用 PIL 的 draft() 按 1/2、1/4、1/8 跳像素解码，CPU/内存省一个量级
- 群晖挂载点里的照片优先走 DSM 的缩略图接口（服务器生成，不用拉原图）
"""
import hashlib
import io
import os
import shutil
import struct
import subprocess

from PIL import Image, ImageOps

CACHE_DIR = os.path.join(os.path.expanduser("~"), ".cache", "zerofilmz", "thumbs")
CACHE_MAX = 800          # 缓存文件上限（JPEG 约 10~20KB/张），超了清掉最旧的一半


def _cache_file(key):
    return os.path.join(CACHE_DIR, key + ".jpg")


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
        if not raw:
            return None
        im = Image.open(io.BytesIO(raw))
        im.load()
        return im.convert("RGB")
    except Exception:
        return None


def _write_cache(key, im):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        dst = _cache_file(key)
        tmp = dst + ".%d.tmp" % os.getpid()
        im.save(tmp, "JPEG", quality=85)
        os.replace(tmp, dst)
        _prune_cache()
    except Exception:
        pass


def _prune_cache():
    try:
        names = [n for n in os.listdir(CACHE_DIR) if n.endswith(".jpg")]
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


def fit(im, size):
    """把任意图缩成不超过 size 的 RGB 缩略图（BILINEAR，320 屏够快够看）。"""
    size = (max(1, int(size[0])), max(1, int(size[1])))
    if im.mode != "RGB":
        im = im.convert("RGB")
    if im.size[0] > size[0] or im.size[1] > size[1]:
        im.thumbnail(size, Image.BILINEAR)
    return im


def cached_thumb(path, size=None):
    """只查磁盘缓存，不碰原图。没命中返回 None。"""
    try:
        key = cache_key(path)
    except OSError:
        return None
    hit = _read_cache(key)
    if hit is not None and size is not None:
        hit = fit(hit, size)
    return hit


def _parse_exif_thumb(exif):
    """从 TIFF/EXIF 字节里抠出 IFD1 的内嵌 JPEG 缩略图（没有返回 None）。"""
    raw = exif
    if raw[:6] in (b"Exif\x00\x00", b"Exif\x00\xff"):
        raw = raw[6:]
    if len(raw) < 8:
        return None
    bo = "<" if raw[:2] == b"II" else ">"
    try:
        if struct.unpack(bo + "H", raw[2:4])[0] != 42:
            return None
        ifd0 = struct.unpack(bo + "I", raw[4:8])[0]
        if ifd0 + 2 > len(raw):
            return None
        n0 = struct.unpack(bo + "H", raw[ifd0:ifd0 + 2])[0]
        nxt = ifd0 + 2 + 12 * n0
        if nxt + 4 > len(raw):
            return None
        ifd1 = struct.unpack(bo + "I", raw[nxt:nxt + 4])[0]
        if not ifd1 or ifd1 + 2 > len(raw):
            return None
        n1 = struct.unpack(bo + "H", raw[ifd1:ifd1 + 2])[0]
        off = ln = None
        for i in range(min(n1, 64)):
            e = ifd1 + 2 + 12 * i
            if e + 12 > len(raw):
                break
            tag, typ = struct.unpack(bo + "HH", raw[e:e + 4])
            val = struct.unpack(bo + "I", raw[e + 8:e + 12])[0]
            if tag == 0x0201:
                off = val
            elif tag == 0x0202:
                ln = val
        if not off or not ln or off + ln > len(raw) or ln < 100:
            return None
        data = raw[off:off + ln]
        if data[:2] != b"\xff\xd8":
            return None
        return data
    except Exception:
        return None


def exif_thumb(path, size):
    """取 JPEG 内嵌 EXIF 缩略图（只读文件头，网络共享上也快），缩到 size；没有返回 None。"""
    try:
        with Image.open(path) as im:
            exif = im.info.get("exif")
        if not exif:
            return None
        data = _parse_exif_thumb(exif)
        if not data:
            return None
        t = Image.open(io.BytesIO(data))
        t.load()
        return fit(t, size)
    except Exception:
        return None


def _external_decode(path, size):
    """Pillow 没编进该格式解码器（如精简版 WebP / AVIF / HEIC）时，
    借外部工具转成 PNG 再读：ffmpeg / dwebp。都没有就返回 None。"""
    w = max(1, int(size[0]))
    attempts = []
    ff = shutil.which("ffmpeg")
    if ff:
        attempts.append([ff, "-v", "error", "-i", path, "-frames:v", "1",
                         "-vf", "scale=%d:-2" % w, "-f", "image2pipe",
                         "-vcodec", "png", "-"])
    dw = shutil.which("dwebp")
    if dw:
        attempts.append([dw, path, "-o", "-"])
    for cmd in attempts:
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               timeout=30)
            if p.returncode == 0 and p.stdout:
                im = Image.open(io.BytesIO(p.stdout))
                im.load()
                return fit(im, size)
        except Exception:
            continue
    return None


def load_thumb(path, size):
    """把图片解码成不超过 size 的缩略图（RGB），优先读磁盘缓存。"""
    size = (max(1, int(size[0])), max(1, int(size[1])))
    hit = cached_thumb(path)
    if hit is not None:
        return fit(hit, size)

    try:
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
            out = fit(im, size)
    except Exception:
        out = _external_decode(path, size)
        if out is None:
            raise

    try:
        _write_cache(cache_key(path), out)
    except OSError:
        pass
    return out


def store_thumb(path, im):
    """把外部拿到的缩略图（如群晖服务器生成的）写入本地缓存。"""
    try:
        st = os.stat(path)
    except OSError:
        return
    try:
        _write_cache(cache_key(path, st), im.convert("RGB") if im.mode != "RGB" else im)
    except Exception:
        pass
