#!/usr/bin/env python3
"""发布前本地自检：拿商店自己的策略脚本，把 meta.json + 图标 + 截图校验一遍。

czdev publish 也会做同样的检查，但它要先登录、而且每次都要重新拉策略脚本；
这个脚本让你在改文案、换截图之后立刻知道会不会被 CI 打回。

用法（先确保 AppBuilder 已克隆，或手动指定策略脚本）：

    python tools/precheck-store.py
    python tools/precheck-store.py --policy /path/to/store_meta_policy.py
    python tools/precheck-store.py --login someone-else

退出码 0 表示可以发布；1 表示有错误。
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

POLICY_URLS = (
    "https://raw.githubusercontent.com/CardputerZero/packages/main/.github/scripts/store_meta_policy.py",
    # 国内直连 raw 常常不通，退到镜像
    "https://gh-proxy.com/https://raw.githubusercontent.com/CardputerZero/packages/main/.github/scripts/store_meta_policy.py",
    "https://cdn.jsdelivr.net/gh/CardputerZero/packages@main/.github/scripts/store_meta_policy.py",
)


def fetch_policy(explicit):
    if explicit:
        return Path(explicit).read_text(encoding="utf-8")
    for url in POLICY_URLS:
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                text = r.read().decode("utf-8")
            if text.lstrip().startswith("<!DOCTYPE"):      # 镜像的错误页
                continue
            return text
        except Exception:
            continue
    return None


def deb_control(deb_path):
    """从 deb 读 control 字段（复用同目录的 dpkg-deb 替代实现）。"""
    shim = Path(__file__).with_name("dpkg-deb.py")
    out = subprocess.run([sys.executable, str(shim), "-f", str(deb_path)],
                         capture_output=True, text=True)
    if out.returncode != 0:
        return {}
    fields = {}
    for line in out.stdout.splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            fields.setdefault(k.strip().lower(), v.strip())
    return fields


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--deb", default=None, help="默认取 dist/ 里最新的 deb")
    ap.add_argument("--policy", help="本地 store_meta_policy.py（离线时用）")
    ap.add_argument("--login", default="Abbbel314", help="GitHub 登录名，写进 author.github")
    args = ap.parse_args()

    root = Path(__file__).resolve().parent.parent
    app_dir = root
    manifest = json.loads((app_dir / "app-builder.json").read_text(encoding="utf-8"))
    pkg = manifest["package_name"]

    deb = Path(args.deb) if args.deb else None
    if deb is None:
        cands = sorted((root / "dist").glob("*.deb"))
        deb = cands[-1] if cands else None
    control = deb_control(deb) if deb and deb.is_file() else {}
    print("包名 %s   版本 %s   deb %s" % (pkg, control.get("version", "?"),
                                         deb.name if deb else "(未找到，跳过 deb 字段)"))

    store = manifest["store"]
    meta = {
        "title": manifest.get("app_name") or pkg,
        "summary": store.get("summary", ""),
        "categories": store.get("categories", []),
        "screenshots": ["screenshots/" + Path(s).name for s in store.get("screenshots", [])],
    }
    for key in ("description", "locales", "license", "source_repo",
                "share_code", "permissions"):
        if store.get(key):
            meta[key] = store[key]
    if store.get("icon"):
        meta["icon"] = Path(store["icon"]).name
    author = dict(store.get("author") or {})
    author["github"] = args.login
    author.setdefault("display_name", args.login)
    meta["author"] = author

    policy = fetch_policy(args.policy)
    if policy is None:
        print("× 拉不到 store_meta_policy.py，用 --policy 指定本地副本")
        return 2

    stage = Path(tempfile.mkdtemp(prefix="precheck-"))
    try:
        pkg_dir = stage / pkg
        (pkg_dir / "screenshots").mkdir(parents=True)
        (pkg_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8")

        missing = []
        if store.get("icon"):
            src = app_dir / store["icon"]
            if src.is_file():
                shutil.copy2(src, pkg_dir / src.name)
            else:
                missing.append(store["icon"])
        for shot in store.get("screenshots", []):
            src = app_dir / shot
            if src.is_file():
                shutil.copy2(src, pkg_dir / "screenshots" / src.name)
            else:
                missing.append(shot)
        if missing:
            print("× 文件缺失：", ", ".join(missing))
            return 1

        script = stage / "policy.py"
        script.write_text(policy, encoding="utf-8")
        err, warn = stage / "e.txt", stage / "w.txt"
        env = dict(os.environ)
        if control.get("maintainer"):
            env["DEB_MAINTAINER"] = control["maintainer"]
        subprocess.run([sys.executable, str(script), pkg, str(pkg_dir), "-",
                        str(err), str(warn)], env=env)

        errors = [l for l in (err.read_text(encoding="utf-8").splitlines() if err.is_file() else []) if l.strip()]
        warns = [l for l in (warn.read_text(encoding="utf-8").splitlines() if warn.is_file() else []) if l.strip()]

        for line in warns:
            print("  ⚠ " + line)
        for line in errors:
            print("  ✗ " + line)
        if errors:
            print("\n× %d 个问题会让 CI 打回，改完再发" % len(errors))
            return 1
        print("\n✓ 商店元数据通过校验%s" % ("" if warns else "，没有警告"))
        return 0
    finally:
        shutil.rmtree(stage, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
