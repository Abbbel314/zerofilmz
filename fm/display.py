"""显示后端：Linux framebuffer（/dev/fb0）写像素；电脑上是空实现。

面板是 ST7789V，fbdev 一般是 **16bpp RGB565**（官方 Python 示例也断言 16bpp），
也可能出现 32bpp，两种都支持。

几个踩过的坑：
1. **不要用 PIL 的 `tobytes("raw", "BGR;16")`**：Pillow 新版（≥11/13）已移除
   从 RGB 到 BGR;16 的 packer，会在真机第一帧抛 ValueError。
   改成 numpy 向量化转换（设备上 apt install python3-numpy），再退化到慢速纯 Python。
2. **不要用一次 `os.write(fd, 全屏)`**：可能短写，画面下半截是旧内容。
   改成 mmap 映射后写入（官方示例也是 mmap）。
3. fb 设备可用环境变量 `APPLAUNCH_LINUX_FBDEV_DEVICE` 覆盖（官方约定）。
"""
import os
import struct

try:            # Windows 上只为跑预览，不需要 fb
    import fcntl
    import mmap
except ImportError:
    fcntl = None
    mmap = None

FBIOGET_VSCREENINFO = 0x4600
FBIOGET_FSCREENINFO = 0x4602

VAR_FMT = "8I"                              # xres, yres, ... bpp 在 offset 24
FIX_FMT = "16sL" + "I" * 6 + "HHHI"         # smem_len = fields[2], line_length = fields[8]


def to_rgb565(img):
    """PIL 图 → RGB565 小端字节串（每个像素 2 字节）。"""
    rgb = img.convert("RGB")
    try:
        import numpy as np
        arr = np.asarray(rgb, dtype=np.uint16)
        r = (arr[..., 0] >> 3) & 0x1F
        g = (arr[..., 1] >> 2) & 0x3F
        b = (arr[..., 2] >> 3) & 0x1F
        return ((r << 11) | (g << 5) | b).astype("<u2").tobytes()
    except ImportError:
        pass
    try:                                     # 老版本 Pillow 还能用这条快路
        return rgb.tobytes("raw", "BGR;16")
    except (ValueError, KeyError):
        pass
    # 最后的兜底：慢（约 50ms/帧），但保证没装 numpy 也能跑
    src = rgb.tobytes()
    out = bytearray(len(src) // 3 * 2)
    j = 0
    for i in range(0, len(src), 3):
        v = ((src[i] >> 3) << 11) | ((src[i + 1] >> 2) << 5) | (src[i + 2] >> 3)
        out[j] = v & 0xFF
        out[j + 1] = v >> 8
        j += 2
    return bytes(out)


def to_rgb32(img, order="bgra"):
    """PIL 图 → 32bpp 字节串。"""
    rgb = img.convert("RGB")
    want = "BGRA" if str(order).lower() == "bgra" else "RGBA"
    try:
        return rgb.tobytes("raw", want)
    except (ValueError, KeyError):
        from PIL import Image
        r, g, b = rgb.split()
        a = Image.new("L", rgb.size, 255)
        parts = (b, g, r, a) if want == "BGRA" else (r, g, b, a)
        return Image.merge("RGBA", parts).tobytes()


def pack(img, bpp=16, order="bgra"):
    return to_rgb565(img) if bpp == 16 else to_rgb32(img, order)


class Framebuffer:
    """把 PIL Image 直接拍到 /dev/fb0（mmap 写入，不怕短写）。"""

    def __init__(self, dev=None, forced_bits=0, byteorder="bgra"):
        self.dev = dev or os.environ.get("APPLAUNCH_LINUX_FBDEV_DEVICE", "/dev/fb0")
        self.byteorder = byteorder
        self.fd = os.open(self.dev, os.O_RDWR)
        self.width, self.height, self.bpp, self.stride, self.smem_len = self._probe()
        if forced_bits:
            self.bpp = forced_bits
        if not self.stride:
            self.stride = self.width * self.bpp // 8
        self.mm = None
        if mmap is not None:
            try:
                self.mm = mmap.mmap(self.fd, self.smem_len or (self.stride * self.height),
                                    mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
            except (OSError, ValueError):
                self.mm = None
        print("[fb] %s %dx%d %dbpp stride=%d%s"
              % (self.dev, self.width, self.height, self.bpp, self.stride,
                 " mmap" if self.mm else " write"))

    def _probe(self):
        w = h = bits = stride = smem = 0
        if fcntl is not None:
            try:
                buf = bytearray(struct.calcsize(VAR_FMT))
                fcntl.ioctl(self.fd, FBIOGET_VSCREENINFO, buf)
                w, h = struct.unpack_from("II", buf, 0)
                bits = struct.unpack_from("I", buf, 24)[0]
            except OSError:
                pass
            try:
                buf2 = bytearray(struct.calcsize(FIX_FMT))
                fcntl.ioctl(self.fd, FBIOGET_FSCREENINFO, buf2)
                fields = struct.unpack(FIX_FMT, buf2)
                smem = fields[2]
                stride = fields[8]
            except OSError:
                pass
        if not w or not h:
            try:
                vs = open("/sys/class/graphics/fb0/virtual_size").read().split(",")
                w, h = int(vs[0]), int(vs[1])
                bits = int(open("/sys/class/graphics/fb0/bits_per_pixel").read())
            except Exception:
                w, h, bits = 320, 170, 16
        return w, h, bits or 16, stride, smem

    def show(self, img):
        canvas = img if img.size == (self.width, self.height) else img.resize((self.width, self.height))
        data = pack(canvas, self.bpp, self.byteorder)
        row_bytes = self.width * self.bpp // 8
        if self.stride == row_bytes:
            self._write(0, data)
        else:
            for y in range(self.height):
                self._write(y * self.stride, data[y * row_bytes:(y + 1) * row_bytes])

    def _write(self, offset, data):
        if self.mm is not None:
            self.mm.seek(offset)
            self.mm.write(data)
            return
        os.lseek(self.fd, offset, os.SEEK_SET)
        view = memoryview(data)
        while view:                       # 防止短写
            n = os.write(self.fd, view)
            view = view[n:]

    def close(self):
        try:
            if self.mm is not None:
                self.mm.close()
        except Exception:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass


class NullDisplay:
    def __init__(self, *a, **k):
        pass

    def show(self, img):
        pass

    def close(self):
        pass
