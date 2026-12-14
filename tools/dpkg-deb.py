#!/usr/bin/env python3
"""dpkg-deb 的最小替代实现（只为让 czdev 在 Windows 上能跑）。

czdev publish 只用到 dpkg-deb 的三个子命令：

    dpkg-deb -f  <deb> <Field>     # 读 control 里的字段（Package/Version/...）
    dpkg-deb --fsys-tarfile <deb>  # 把未压缩的 data.tar 写到 stdout
    dpkg-deb -c  <deb>             # 列包内文件

.deb 结构就是「ar 归档 + 三个成员」（debian-binary / control.tar.* / data.tar.*），
读它不需要任何 Debian 工具。这里另外支持 -I/--info 与 --control，方便排查。

不实现解包、安装、签名——那些交给设备上的真 dpkg。
"""

import bz2
import gzip
import io
import lzma
import sys
import tarfile
import time


def die(msg):
    sys.stderr.write("dpkg-deb: %s\n" % msg)
    raise SystemExit(2)


def ar_members(path):
    """按顺序产出 (成员名, 原始字节)。"""
    try:
        f = open(path, "rb")
    except OSError as e:
        die("cannot open '%s': %s" % (path, e.strerror))
    with f:
        if f.read(8) != b"!<arch>\n":
            die("'%s' is not a Debian format archive" % path)
        while True:
            hdr = f.read(60)
            if len(hdr) < 60:
                break
            name = hdr[0:16].decode("latin-1").strip()
            try:
                size = int(hdr[48:58].decode("latin-1").strip() or "0")
            except ValueError:
                die("corrupt ar header in '%s'" % path)
            data = f.read(size)
            if size % 2:                      # 成员之间 2 字节对齐
                f.read(1)
            yield name.rstrip("/"), data


def decompress(name, data):
    if name.endswith(".gz"):
        return gzip.decompress(data)
    if name.endswith(".xz"):
        return lzma.decompress(data)
    if name.endswith(".bz2"):
        return bz2.decompress(data)
    if name.endswith(".zst"):
        try:
            from compression import zstd          # Python 3.14+
        except ImportError:
            try:
                import zstandard                   # 可选依赖
            except ImportError:
                die("cannot decompress %s (need zstd support)" % name)
            return zstandard.ZstdDecompressor().decompress(data)
        return zstd.decompress(data)
    return data


def read_member(path, prefix):
    for name, data in ar_members(path):
        if name.startswith(prefix):
            return name, decompress(name, data)
    return None, None


def control_bytes(path):
    name, tar = read_member(path, "control.tar")
    if tar is None:
        die("'%s' has no control member" % path)
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        for cand in ("./control", "control"):
            try:
                return tf.extractfile(cand).read()
            except KeyError:
                continue
    die("'%s' control archive has no ./control" % path)


def parse_control(raw):
    """返回 [(字段名, 值)]，保留顺序，续行按 Debian 规则折回。"""
    fields, key, buf = [], None, []
    for line in raw.decode("utf-8", "replace").splitlines():
        if line.startswith((" ", "\t")) and key:     # 续行
            buf.append(line.strip())
            continue
        if key:
            fields.append((key, "\n".join(buf)))
        if not line.strip():
            key, buf = None, []
            continue
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        key, buf = key.strip(), [val.strip()]
    if key:
        fields.append((key, "\n".join(buf)))
    return fields


def cmd_field(path, names):
    fields = parse_control(control_bytes(path))
    table = {k.lower(): v for k, v in fields}
    if not names:
        for k, v in fields:
            sys.stdout.write("%s: %s\n" % (k, v))
        return 0
    rc = 0
    out = []
    for n in names:
        v = table.get(n.lower())
        if v is None:
            rc = 1
            continue
        out.append(v)
    sys.stdout.write("\n".join(out) + ("\n" if out else ""))
    return rc


def cmd_fsys_tarfile(path):
    name, tar = read_member(path, "data.tar")
    if tar is None:
        die("'%s' has no data member" % path)
    sys.stdout.buffer.write(tar)          # 二进制直出，不能被文本层碰
    sys.stdout.buffer.flush()
    return 0


def cmd_contents(path, verbose):
    name, tar = read_member(path, "data.tar")
    if tar is None:
        die("'%s' has no data member" % path)
    lines = []
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        for m in tf.getmembers():
            if m.isdir():
                mode = "-" + ("rwxr-xr-x" if m.mode & 0o111 else "rw-r--r--")
            elif m.issym():
                mode = "lrwxrwxrwx"
            else:
                mode = "-" + ("rwxr-xr-x" if m.mode & 0o111 else "rw-r--r--")
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(m.mtime or 0))
            owner = "root/root"
            shown = m.name if m.name.startswith(("/", "./")) else "./" + m.name
            if m.isdir() and not shown.endswith("/"):
                shown += "/"
            lines.append("%s %s %7d %s %s" % (mode, owner, m.size, stamp, shown))
    sys.stdout.write("\n".join(lines) + ("\n" if lines else ""))
    return 0


def cmd_info(path):
    fields = parse_control(control_bytes(path))
    sys.stdout.write(" new Debian package, version 2.0\n")
    for k, v in fields:
        sys.stdout.write(" %s: %s\n" % (k, v))
    return cmd_contents(path, verbose=True)


def main(argv):
    if not argv:
        die("no command specified")
    if argv[0] in ("--version", "-v"):
        sys.stdout.write("dpkg-deb shim (pure Python, for czdev)\n")
        return 0

    field_names, verbose, action, paths = [], False, None, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-f", "--field", "--show", "-W"):
            action = "field"
        elif a == "--fsys-tarfile":
            action = "fstree"
        elif a in ("-c", "--contents"):
            action = "contents"
            verbose = True
        elif a in ("-I", "--info"):
            action = "info"
        elif a == "--control":
            action = "control"
        elif a in ("-v", "--verbose"):
            verbose = True
        elif a.startswith("-"):
            die("unsupported option '%s'" % a)
        else:
            (field_names if action == "field" and paths else paths).append(a)
        i += 1

    if not paths:
        die("need a .deb path")
    path = paths[-1]
    # -f 之后可能跟多个字段名；它们被收进 field_names，不是路径
    rest = field_names or [p for p in paths if p != path]

    if action == "field":
        return cmd_field(path, rest)
    if action == "fstree":
        return cmd_fsys_tarfile(path)
    if action == "contents":
        return cmd_contents(path, verbose)
    if action == "info":
        return cmd_info(path)
    if action == "control":
        sys.stdout.buffer.write(control_bytes(path))
        sys.stdout.buffer.flush()
        return 0
    die("no command specified")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
