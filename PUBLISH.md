# 发布到 CardputerZero 应用商店

包名 **`zerofilmz`**（先到先得，首次发布者拥有）、share_code **`ZFLM`**、
应用名 **ZeroFilmz**。

## 现在到哪一步了

| 项目 | 状态 |
|---|---|
| `.deb` 包 | ⬜ 还没打（本机没有 dpkg-deb，去设备上跑 `./build-deb.sh`） |
| `app-builder.json` | ✅ 已填（分类 Media + System，权限只有 network=true） |
| 商店截图 | ✅ 3 张，正好 320×170（`assets/images/screenshot01-03.png`） |
| 图标 | ✅ `packaging/icon.png`，256×256 正方形（官方文档就是这个路径） |
| LICENSE | ✅ MIT |
| `.desktop` 的 Icon | ✅ `share/images/zerofilmz.png`（包内路径，见下面「最容易踩的一条」） |
| GitHub 仓库 | ⬜ 还没建 |
| 真机演示视频 | ⬜ **需要设备**（首次上架强制要求） |
| GitHub 登录 | ⬜ **需要你本人** |

## 为什么必须你本人操作

商店的发布链路是 GitHub PR，三条硬约束都绑在账号上：

1. **包名归属**：`zerofilmz` 这个名字按 GitHub 登录名先到先得，谁先发布就归谁。
2. **认证方式**：`czdev login` 走 GitHub OAuth device flow，要在浏览器里点授权。
3. **首次上架必须传视频**：PR 评论区要贴一段真机演示（启动 → 连 NAS → 看图/放歌 → 退出），没有不批。

## 机器到手后的操作

```bash
# 1. 在设备上打 deb（本机 Windows 上打不了，缺 dpkg-deb）
scp -r ZeroFilmz pi@<设备IP>:~/
ssh pi@<设备IP>
cd ~/ZeroFilmz && ./build-deb.sh          # 产出 dist/zerofilmz_0.2.2_arm64.deb

# 2. 建仓库并推代码（网页建空仓库即可，不要勾 README）
git init && git add -A && git commit -m "ZeroFilmz 0.1.1"
git remote add origin git@github.com:Abbbel314/zerofilmz.git
git push -u origin main

# 3. 拿上架工具（纯 Python，不用 Rust）
git clone https://github.com/CardputerZero/AppBuilder.git
cd AppBuilder && ./czdev login        # 浏览器里点授权

# 4. 回到项目目录发布
cd /path/to/ZeroFilmz
/path/to/AppBuilder/czdev bump    --deb dist/zerofilmz_0.2.2_arm64.deb
/path/to/AppBuilder/czdev publish --deb dist/zerofilmz_0.2.2_arm64.deb
```

也可以把仓库丢给 AppBuilder 的 GitHub Actions 在线交叉编译，或用网页上传：
<https://dev.cardputer.cc/>

## 视频怎么录

设备上先验一遍再录：

```bash
sudo apt install --no-install-recommends ./zerofilmz_0.2.2_arm64.deb
zerofilmz --probe          # 先确认 framebuffer / 键盘 / 字体 / numpy
zerofilmz                  # 进界面
```

30 秒足够：启动 → 浏览 NAS 目录 → 打开一张照片左右翻 → 放一首歌（进度条走）→ Esc 退出。

## 上传门户会查什么（最容易踩的一条）

`.desktop` 里的 `Icon=` 必须写成**包内路径**，门户的 `site/debparse.js` 只认两种：

```
Icon=share/images/zerofilmz.png                        # 相对 /usr/share/APPLaunch/
Icon=usr/share/APPLaunch/share/images/zerofilmz.png    # 或者写全
```

写裸名字 `zerofilmz` 会被判「.desktop 声明的图标未打进包里」，同时商店图标为空。
ZeroFilmz 已经是第一种写法（`packaging/zerofilmz.desktop` 和 `install.sh` 里都改了）。

**网页上传时，图标必须在表单里手动选。** 门户不会把 deb 里的图标带上去：
前端只用 deb 解析结果判断「图标这项不为空」，提交时只发送手动挑选的那张。
同理，分享码输入框里的 `MYAP` 只是占位提示，值会被当真提交，服务端按模板占位驳回。

上传前本地跑一次，结论和网页上完全一致（需要 node）：

```bash
python tools/check-portal.py
# pass   .desktop: usr/share/APPLaunch/applications/zerofilmz.desktop
# pass   图标: usr/share/APPLaunch/share/images/zerofilmz.png
# 判定: pass
```

文案、截图改完想先看看会不会被 CI 打回：

```bash
python tools/precheck-store.py        # 拉商店自己的策略脚本校验 meta + 图标 + 截图
```

## 发版前最后检查

- [ ] `assets/images/` 里的截图和当前界面一致（改过 UI 就重跑 `python preview.py` 并替换）
- [ ] `python tools/check-portal.py` 判定 pass（`.desktop` 的 `Icon` 是包内路径）
- [ ] `app-builder.json` 的 `version` 和 deb 文件名里的版本一致
- [ ] `source_repo` 指向真实公开仓库
- [ ] 权限声明只留 `network: true`（现在就是）
- [ ] `python smoke.py` 全流程通过
