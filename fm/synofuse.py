#!/usr/bin/env python3
"""把群晖 DSM（File Station API）桥成 FUSE 本地目录。

由 fm/smb.py 的 `_mount_dsm()` 在后台拉起：
    python3 synofuse.py <挂载点> <连接配置.json> [状态文件.json]

状态文件（JSON）由本进程写：
    启动成功 → {"ok": true, "did": "<设备令牌>"}
    启动失败 → {"ok": false, "error": "...", "need_otp": true/false}
父进程轮询这个文件判断连接结果（这样登录失败时能把 OTP/密码错误
直接弹到界面上，而不是丢一句「挂载失败」）。

依赖：python3-fuse（Debian: apt install python3-fuse，用系统的
libfuse2/3 跑纯用户态 FUSE，不需要 root）。
"""
import errno
import json
import os
import posixpath
import stat as stmod
import sys
import time
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import fuse  # noqa: E402

fuse.fuse_python_api = (0, 2)

from synodsm import DsmClient, DsmError  # noqa: E402

CACHE_TTL = 12.0


class DsmFuse(fuse.Fuse):
    def __init__(self, client, share, *args, **kw):
        super().__init__(*args, **kw)
        self.client = client
        p = (share.get("path") or "").strip().strip("/")
        self.base = ("/" + p) if p else ""     # "" = root 显示共享文件夹列表
        self.uid = os.getuid()
        self.gid = os.getgid()
        self._cache = {}          # DSM 目录路径 -> (时间戳, {名字: info})
        self._reader = None       # (DSM 路径, HTTP 响应, 当前位置)

    # ------------------------------------------------------------ 路径映射

    def _dpath(self, fuse_path):
        """FUSE 路径 → DSM 绝对路径。"""
        p = posixpath.normpath(fuse_path or "/")
        if not p.startswith("/"):
            p = "/" + p
        if self.base:
            return self.base if p == "/" else self.base + p
        return p

    def _split(self, fuse_path):
        """FUSE 路径 → (父目录 FUSE 路径, 文件名)。"""
        p = posixpath.normpath(fuse_path or "/")
        return posixpath.dirname(p), posixpath.basename(p)

    # ------------------------------------------------------------ 目录缓存

    def _children(self, fuse_dir, force=False):
        dpath = self._dpath(fuse_dir)
        now = time.monotonic()
        hit = self._cache.get(dpath)
        if hit and not force and now - hit[0] < CACHE_TTL:
            return hit[1]
        if not self.base and dpath == "/":
            files = self.client.list_shares()
        else:
            files = self.client.list_folder(dpath)
        table = {}
        for f in files:
            if f.get("name"):
                table[f["name"]] = f
        self._cache[dpath] = (now, table)
        return table

    def _invalidate(self, fuse_path):
        self._cache.pop(self._dpath(fuse_path), None)

    def _lookup(self, fuse_path):
        parent, name = self._split(fuse_path)
        table = self._children(parent)
        info = table.get(name)
        if info is None:
            table = self._children(parent, force=True)
            info = table.get(name)
        return info

    # ------------------------------------------------------------ FUSE 回调

    def getattr(self, path):
        if posixpath.normpath(path) == "/":
            st = fuse.Stat()
            st.st_mode = stmod.S_IFDIR | 0o555
            st.st_nlink = 2
            st.st_size = 4096
            st.st_uid = self.uid
            st.st_gid = self.gid
            now = int(time.time())
            st.st_atime = st.st_mtime = st.st_ctime = now
            return st
        try:
            info = self._lookup(path)
        except DsmError:
            return -errno.EIO
        if info is None:
            return -errno.ENOENT
        st = fuse.Stat()
        now = int(time.time())
        if info.get("isdir"):
            st.st_mode = stmod.S_IFDIR | 0o555
            st.st_nlink = 2
            st.st_size = 4096
        else:
            st.st_mode = stmod.S_IFREG | 0o444
            st.st_nlink = 1
            st.st_size = int(info.get("size") or 0)
        st.st_uid = self.uid
        st.st_gid = self.gid
        mtime = int(info.get("mtime") or now) or now
        st.st_atime = st.st_mtime = st.st_ctime = mtime
        return st

    def readdir(self, path, offset):
        try:
            table = self._children(path)
        except DsmError:
            return -errno.EIO
        yield fuse.Direntry(".")
        yield fuse.Direntry("..")
        for name in sorted(table):
            info = table[name]
            typ = stmod.S_IFDIR if info.get("isdir") else stmod.S_IFREG
            yield fuse.Direntry(name, type=typ)

    def open(self, path, flags):
        acc = flags & (os.O_RDONLY | os.O_WRONLY | os.O_RDWR)
        if acc in (os.O_WRONLY, os.O_RDWR) or (flags & (os.O_TRUNC | os.O_APPEND)):
            return -errno.EROFS
        try:
            info = self._lookup(path)
        except DsmError:
            return -errno.EIO
        if info is None:
            return -errno.ENOENT
        if info.get("isdir"):
            return -errno.EISDIR
        return 0

    def _close_reader(self):
        r = self._reader
        self._reader = None
        if r:
            try:
                r[1].close()
            except Exception:
                pass

    def _open_reader(self, dpath, offset):
        self._close_reader()
        resp = self.client.open_download(dpath, offset=offset)
        self._reader = (dpath, resp, int(offset))

    def read(self, path, size, offset):
        if size <= 0:
            return b""
        dpath = self._dpath(path)
        offset = int(offset)
        r = self._reader
        if not r or r[0] != dpath or r[2] != offset:
            try:
                self._open_reader(dpath, offset)
            except DsmError:
                try:
                    self.client.login()
                    self._open_reader(dpath, offset)
                except Exception:
                    return -errno.EIO
            except Exception:
                return -errno.EIO
            r = self._reader
        try:
            data = r[1].read(size)
        except Exception:
            # 连接被 NAS 掐了：从当前位置重开一次
            try:
                self._open_reader(dpath, offset)
                data = self._reader[1].read(size)
            except Exception:
                self._close_reader()
                return -errno.EIO
        if not data:
            return b""
        self._reader = (dpath, self._reader[1], offset + len(data))
        return data

    def release(self, path, flags):
        if self._reader and self._reader[0] == self._dpath(path):
            self._close_reader()
        return 0

    def statfs(self, path=None):
        sv = fuse.StatVfs()
        sv.f_bsize = sv.f_frsize = 4096
        # 只是个展示值；App 判断剩余空间用的是下载目标（本机）的磁盘
        sv.f_blocks = 1024 * 1024 * 1024
        sv.f_bfree = sv.f_bavail = sv.f_blocks // 2
        sv.f_files = sv.f_ffree = 1000000
        sv.f_namemax = 255
        return sv

    def access(self, path, mode):
        if posixpath.normpath(path) == "/":
            return 0
        try:
            info = self._lookup(path)
        except DsmError:
            return -errno.EIO
        if info is None:
            return -errno.ENOENT
        if mode & os.W_OK and info.get("isdir"):
            return 0
        return 0 if mode != os.X_OK or info.get("isdir") else -errno.EACCES

    # ------------------------------------------------------------ 写操作（可选）

    def unlink(self, path):
        try:
            self.client.delete(self._dpath(path), recursive=False)
        except DsmError:
            return -errno.EIO
        self._invalidate(posixpath.dirname(path))
        return 0

    def rmdir(self, path):
        try:
            self.client.delete(self._dpath(path), recursive=False)
        except DsmError:
            return -errno.EIO
        self._invalidate(posixpath.dirname(path))
        return 0

    def mkdir(self, path, mode=0o755):
        parent, name = self._split(path)
        try:
            self.client.create_folder(self._dpath(parent), name)
        except DsmError:
            return -errno.EIO
        self._invalidate(parent)
        return 0

    def rename(self, old, new):
        op, on = self._split(old)
        np, nn = self._split(new)
        if posixpath.normpath(op) != posixpath.normpath(np):
            return -errno.EXDEV
        try:
            self.client.rename(self._dpath(old), nn)
        except DsmError:
            return -errno.EIO
        self._invalidate(op)
        return 0


def _write_status(path, obj):
    if not path:
        return
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass


def main(argv):
    # 手工调试：synofuse.py <挂载点> <配置文件> [状态文件]
    if len(argv) < 2:
        print("用法: synofuse.py <mountpoint> <share.json> [status.json]")
        return 2
    mp, cfg_path = argv[0], argv[1]
    status_path = argv[2] if len(argv) > 2 else ""
    with open(cfg_path, "r", encoding="utf-8") as f:
        share = json.load(f)

    client = DsmClient(
        share.get("host", ""), share.get("port") or 0,
        share.get("https", True), share.get("user", ""),
        share.get("password", ""), otp=share.get("otp", ""),
        device_id=share.get("device_id", ""),
    )
    try:
        client.login()
    except DsmError as ex:
        _write_status(status_path, {"ok": False, "error": str(ex),
                                    "need_otp": ex.need_otp, "code": ex.code})
        sys.stderr.write("login failed: %s\n" % ex)
        return 1
    except Exception as ex:  # 兜底：别让父进程等到超时
        _write_status(status_path, {"ok": False, "error": "连接失败：%s" % (str(ex)[:60],)})
        traceback.print_exc()
        return 1

    _write_status(status_path, {"ok": True, "did": client.did})

    fs = DsmFuse(client, share)
    fs.multithreaded = False
    try:
        fs.parse(["-f", "-o", "fsname=zerofilmz-dsm,nonempty", mp])
        return fs.main() or 0
    except Exception:
        traceback.print_exc()
        return 1
    finally:
        try:
            client.logout()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
