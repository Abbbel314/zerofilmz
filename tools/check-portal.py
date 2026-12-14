#!/usr/bin/env python3
"""用开发者门户（dev.cardputer.cc）自己的校验器检查 deb。

门户上传时的那份前端代码在 CardputerZero/dev-portal 的 `site/debparse.js`，
它会检查 .desktop、图标、安装路径、maintainer 脚本等。这个脚本把它拉下来，
用 node 在本地跑一遍，报出与网页上一模一样的结论，省得反复上传试错。

之所以要单独做：`.desktop` 里的 `Icon=` 必须是**包内路径**，要么写全
（`usr/share/APPLaunch/share/images/x.png`），要么写相对 APPLaunch 的路径
（`share/images/x.png`）。只写裸名字 `x` 时 debparse 会去 deb 根目录找 `x`，
找不到就报「.desktop 声明的图标未打进包里」。

用法：
    python tools/check-portal.py                 # 检查 dist/ 里最新的 deb
    python tools/check-portal.py --deb path.deb
    python tools/check-portal.py --js path/debparse.js   # 离线：用本地副本
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

SOURCE_URLS = (
    "https://api.github.com/repos/CardputerZero/dev-portal/contents/site/debparse.js",
    "https://raw.githubusercontent.com/CardputerZero/dev-portal/main/site/debparse.js",
    "https://gh-proxy.com/https://raw.githubusercontent.com/CardputerZero/dev-portal/main/site/debparse.js",
)

RUNNER = """
import { parseDeb } from "./debparse.mjs";
import fs from "node:fs";
import zlib from "node:zlib";

const buf = fs.readFileSync(process.argv[2]);
const res = await parseDeb(buf, {
  gzip: async (u8) => new Uint8Array(zlib.gunzipSync(Buffer.from(u8))),
});

const color = { pass: "\\u001b[32m", info: "\\u001b[36m",
                warn: "\\u001b[33m", danger: "\\u001b[31m" };
for (const [lvl, msg] of res.report) {
  console.log(`${color[lvl] || ""}${lvl.padEnd(6)}\\u001b[0m ${msg}`);
}
console.log("");
console.log("判定:", res.verdict);
console.log("图标:", res.icon ? `${res.icon.path} (PNG=${res.icon.isPng})` : "无");
if (res.badPaths && res.badPaths.length) {
  console.log("不合规安装路径:");
  for (const p of res.badPaths) console.log("   ", p);
}
process.exit(res.verdict === "danger" ? 1 : 0);
"""


def fetch_js(explicit):
    if explicit:
        return Path(explicit).read_text(encoding="utf-8")

    for url in SOURCE_URLS:
        try:
            with urllib.request.urlopen(url, timeout=25) as r:
                body = r.read().decode("utf-8")
            if "api.github.com" in url:
                body = json.loads(body).get("content", "")
                import base64
                body = base64.b64decode(body).decode("utf-8")
            if "parseDeb" in body:
                return body
        except Exception:
            continue
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--deb", help="默认取 dist/ 里最新的 deb")
    ap.add_argument("--js", help="本地 debparse.js（离线时用）")
    args = ap.parse_args()

    root = Path(__file__).resolve().parent.parent
    deb = Path(args.deb) if args.deb else None
    if deb is None:
        cands = sorted((root / "dist").glob("*.deb"))
        if not cands:
            print("dist/ 里没有 deb，先跑 python pack_deb.py", file=sys.stderr)
            return 2
        deb = cands[-1]
    if not deb.is_file():
        print("找不到 %s" % deb, file=sys.stderr)
        return 2

    node = shutil.which("node")
    if not node:
        print("需要 node（门户的前端校验器是 JS）：https://nodejs.org/", file=sys.stderr)
        return 2

    src = fetch_js(args.js)
    if src is None:
        print("拉不到 dev-portal 的 debparse.js，用 --js 指定本地副本", file=sys.stderr)
        return 2

    print("检查 %s（%d KB）\n" % (deb.name, deb.stat().st_size // 1024))
    sys.stdout.flush()          # node 的输出直接写终端，先把自己的冲出去，免得顺序错乱
    stage = Path(tempfile.mkdtemp(prefix="portalcheck-"))
    try:
        (stage / "debparse.mjs").write_text(src, encoding="utf-8")
        (stage / "runner.mjs").write_text(RUNNER, encoding="utf-8")
        r = subprocess.run([node, str(stage / "runner.mjs"), str(deb.resolve())], cwd=stage)
        return r.returncode
    finally:
        shutil.rmtree(stage, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
