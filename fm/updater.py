"""在线更新：查 GitHub Release、下载新 deb、交给现有 helper 安装。

设计要点：
  * 只认本仓库 releases 里的 zerofilmz_*_arm64.deb，别的资产一律忽略。
  * GitHub API 直连不通时自动回退 gh-proxy.com（设备上常见）。
  * 版本比较按数字段，不看 tag 前缀（v0.1.2 -> (0,1,2)）。
  * 下载落点固定 ~/.cache/zerofilmz/install/，正好是 deb-install helper
    唯一接受的目录，装完由 app.py 复用同一条安装链路。
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

REPO = "Abbbel314/zerofilmz"
API_LATEST = "https://api.github.com/repos/%s/releases/latest" % REPO


class Cancelled(Exception):
    """下载被用户取消（Esc）。"""


PROXY = "https://gh-proxy.com/"
UA = "zerofilmz-updater/1.0"
TIMEOUT = 20
MAX_DEB = 500 * 1024 * 1024          # 和 helper 的 500MB 上限对齐
ASSET_RE = re.compile(r"^zerofilmz_.*_arm64\.deb$")


def parse_version(s):
    """v0.1.2 / 0.1.2 -> (0,1,2)；非数字段按 0，便于比较。"""
    nums = re.findall(r"\d+", str(s or ""))
    v = tuple(int(n) for n in nums[:3]) if nums else (0,)
    return v + (0,) * (3 - len(v))       # 补齐三位，(0,2) == (0,2,0)


def version_text(v):
    return ".".join(str(n) for n in v)


def _get(url):
    """GET 返回 bytes；直连失败自动走 gh-proxy。"""
    last = None
    for u in (url, PROXY + url if url.startswith("https://") else None):
        if not u:
            continue
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA,
                                                     "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read()
        except (urllib.error.URLError, OSError, TimeoutError) as ex:
            last = ex
    raise last or OSError("无法连接更新服务器")


def check(current_version):
    """查最新版本。返回 dict（有更新）或 None（已是最新/没 release）。

    dict 字段：version(str), tag(str), url(str), size(int), notes(str)
    """
    raw = _get(API_LATEST)
    info = json.loads(raw.decode("utf-8", "replace"))
    tag = info.get("tag_name") or ""
    ver = parse_version(tag)
    if ver <= parse_version(current_version):
        return None
    asset = None
    for a in info.get("assets") or []:
        if ASSET_RE.match(a.get("name") or ""):
            asset = a
            break
    if not asset:
        raise RuntimeError("新版本没有 arm64 安装包")
    return {
        "version": version_text(ver),
        "tag": tag,
        "url": asset.get("browser_download_url") or "",
        "size": int(asset.get("size") or 0),
        "notes": (info.get("body") or "").strip().splitlines()[:3],
    }


def download(url, dest_dir, on_progress=None, should_cancel=None):
    """下载 deb 到 dest_dir，返回最终路径。on_progress(0..1)。

    should_cancel() 返回 True 时抛 Cancelled 并清掉 .part 文件。
    """
    os.makedirs(dest_dir, exist_ok=True)
    name = os.path.basename(urllib.parse.urlsplit(url).path) or "zerofilmz-update.deb"
    if not ASSET_RE.match(name):
        raise RuntimeError("拒绝下载非 zerofilmz 安装包")
    dest = os.path.join(dest_dir, name)
    tmp = dest + ".part"

    last = None
    for u in (url, PROXY + url if url.startswith("https://") else None):
        if not u:
            continue
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                total = int(r.headers.get("Content-Length") or 0)
                if total > MAX_DEB:
                    raise RuntimeError("安装包超过 500MB")
                done = 0
                with open(tmp, "wb") as f:
                    while True:
                        if should_cancel and should_cancel():
                            raise Cancelled()
                        buf = r.read(1 << 16)
                        if not buf:
                            break
                        f.write(buf)
                        done += len(buf)
                        if done > MAX_DEB:
                            raise RuntimeError("下载超过 500MB")
                        if on_progress and total:
                            on_progress(min(1.0, done / total))
            os.replace(tmp, dest)
            return dest
        except Cancelled:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as ex:
            last = ex
    raise last or OSError("下载失败")
