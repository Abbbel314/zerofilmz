# ZeroFilmz · CardputerZero 媒体文件管理器

在 CardputerZero（320×170、46 键、Debian arm64）上直接浏览 NAS 文件的原生小应用。
不是网页、不是终端套壳：自己写 `/dev/fb0` 出画面，自己读 `/dev/input/event*` 收键盘。

```
文件名、大小、图标一目了然；4~8 键正对屏幕下方，最常用的动作都在那儿。
```

**界面按机身系统内置 UI 的规范做的**，不是自己发明一套：

| 项目 | 取值 | 来源 |
|---|---|---|
| 色调 | Naive UI 深色 token：底 `#101014`、卡片 `#18181C`、主色 `#63E2B7` | 官方 `view/ui_const.h` |
| 版式 | 标题栏 30px + 内容 110px + 导航栏 30px | 官方 `kTitleBarHeight` / `kNavBarHeight` |
| 图标 | Phosphor-Fill 字体（同码位），16/18/22px | 官方 `assets/fonts` |
| 面板 | 292×146、圆角 6、1px 描边 | 官方 `help_popup` |
| 字体 | 中文正文 14px、标题 14–15px 中黑 | 官方排版约定 |

`config.json` 里 `"appearance"` 可以切 `light`，那套色值同样是官方的 Naive UI 浅色 token。

---

## 1. 它做得到 / 做不到

**做得到**

- 浏览 cifs 挂载的 NAS 目录（视频 / 照片 / 音乐 / 备份），多存储位置切换
- **应用内连 NAS**：不用命令行，机器上按几下键就能连，支持 **SMB / NFS / SFTP / FTP / 群晖(WebDAV)**；
  多条连接、记住密码、随时断开（挂载都是只读）
- 文件类型图标：文件夹、图片、视频、音频、文本、压缩包
- **照片**：全屏预览、左右翻页；**不直接解原图**——首次打开先抠 JPEG 内嵌的 EXIF 缩略图
  垫屏（只读文件头），后台再用 `draft` 按屏幕尺寸降采样解码清晰版并落盘缓存
  （`~/.cache/zerofilmz/thumbs`，JPEG），二次查看秒开；群晖挂载点里的照片优先取
  NAS 服务器生成的缩略图（不用拉几十 MB 原图）；后台线程解码翻页不卡界面；
  **WebP / AVIF 等 Pillow 缺解码器的格式自动调 `ffmpeg`/`dwebp` 兜底解码**；
  看图时按 `i` 放大、`o` 缩小（每次 0.5 倍，1.0~4.0 倍），**等比缩放不拉伸**：宽高同倍率放大，
  没填满屏幕的方向居中留黑边（正方形/竖图放大时两侧会有边）；**放大后可用方向键 / `F` `X` `Z` `C`
  平移画面**（`F`/上=上移、`X`/下=下移、`Z`/左=左移、`C`/右=右移），`4`/`5` 仍是上一张/下一张，
  `6` 复位缩放和位置，翻页自动复位
- **音乐**：后台播放，`6` 暂停/继续、`4/5` 切歌、`7` 停 —— 暂停是真的停（mpv 走 IPC，
  进度条和 `1:23 / 4:05` 都来自播放器本身）；**切歌复用同一个 mpv 进程**（IPC `loadfile`，
  不重启、不重新探测时长），带缓存/预读并关掉封面/字幕扫描，NAS 上的无损大文件也不卡；
  没有 mpv 时用 `ffplay`，暂停靠挂起进程，进度按墙钟推算，同样能用；
  按 `ESC` 回列表继续播，标题栏显示 `♪`
- **视频**：交给 `mpv --vo=drm --hwdec=auto` 全屏播放（设备有 H.264 硬解），退出后自动回到列表；
  带适度缓存/预读（`--cache=yes`、4 秒/6MiB，起播不等缓冲）；**帧率优化**：
  `--sws-scaler=fast-bilinear --sws-fast=yes`（高清缩到 320 宽用快算法）、
  `--vd-lavc-fast --vd-lavc-skiploopfilter=all`（软解减负，硬解不受影响）、
  `--framedrop=decoder`（解码跟不上时丢弃非关键帧，保持音画同步）；
  **播放器非阻塞启动，播放中按 `Esc` / `空格` / `5` / `q` 随时退出回列表**（播完也自动回）
- 文本 / Markdown / 字幕 / 代码预览（UTF-8 / GBK 自动识别，按屏滚动）
- 文件管理：复制 / 剪切 / 粘贴（菜单里，跨本机与 NAS 都行）、下载到本机
  `~/Downloads`（带进度条）、重命名、新建文件夹、删除
- **侧载安装 .deb**：选中 `.deb` 直接按 `Enter` / `4`（或菜单 →「安装到本机」）弹确认，
  走 sudo 免密调 `/usr/sbin/zerofilmz-deb-install` 装到本机（先校验包元数据 + 架构，
  只认 arm64/all），装完回主页就能看到新 app —— 不用再开电脑 `scp` + `dpkg -i`
- **在线更新**：菜单末项「检查更新」→ 查 GitHub 最新 Release（直连不通自动走 gh-proxy），
  有新版本就弹确认，确认后后台下载 deb 到 cache 并复用同一套 sudo 安装链路；
  当前版本显示在菜单该项右侧（版本号来自 `fm/version.py`，打包脚本也读它）
- 按名称 / 时间 / 大小排序，字母键快速跳转

**做不到（写清楚免得期待落空）**

- 不做在线转码推流：播放靠设备上的 `mpv`/`ffmpeg`，没装就只显示文件信息
- 4K/HEVC 这类超规格片源在 CM0 上会卡，能播的是 H.264/MPEG-4 1080p
- 没有缩略图墙：1GHz 的 CM0 生成缩略图太慢，列表用类型图标更实在
- 不支持输入长文本（46 键组合键，重命名够用就行）
- 侧载只认 `.deb`：`.tar.gz`、AppImage、x86_64 的包一律拒装；装完也不会自动刷新
- 在线更新依赖设备能出公网（GitHub API 直连不通时会试 gh-proxy.com）；没有网络的机器只能用侧载
  APPLaunch 主页，退出重进才看见新图标；缺依赖时脚本会试一次 `apt-get -f install`，
  离线环境下会直接报缺哪个依赖

---

## 2. 真机能不能跑？需要 C++ / LVGL 吗？

**不需要，纯 Python 就够。** 这不是我的判断，官方就是这么支持的：

- 官方 `AppBuilder/examples/` 里有 **`Python_FrameBuffer_HelloWorld`**，做法一样：PIL 画图 →
  `ioctl` 探测 `/dev/fb0` → mmap 写入。它的 `requirements.txt` 是 `Pillow` + `numpy` + `evdev`。
- 它的 `packaging/` 给了 `.desktop`、`Depends: python3, python3-pil, python3-numpy, python3-evdev`
  和 postinst（把用户加进 `video`/`input` 组）——我们的 `install.sh` 就是照这个套路写的。
- 官方对 Python 的定位写得很直白：适合 320×170 小工具和快速原型，**不追求高帧率**；
  需要流畅动画再上 C / LVGL / SDL2。

这台机器上：界面和文件操作由 Python 做，视频解码交给 `mpv`（走硬解），
**没有哪一环必须用 C++**。

**实测（本机 x86；折算到 CM0 的 A53@1GHz 大约 ×6~8）**

| 动作 | 本机 | 真机估算 | 结论 |
|---|---|---|---|
| 整屏渲染 | 1.2 ms | 8–10 ms | 30fps 有余量 |
| RGB565 打包（有 numpy） | 1.1 ms | 8 ms | 可接受 |
| RGB565 打包（**没** numpy） | 28.6 ms | 200 ms+ | 所以 numpy 是硬要求 |
| 4000×3000 JPEG 缩到屏幕 | 19 ms | 150 ms | 翻照片会顿一下，可接受 |
| 扫描 1000 个文件 + 排序 | 10 ms | 80 ms | 可接受 |

**真机上必须齐的东西**（`install.sh` 全都会装）

| 项 | 为什么 |
|---|---|
| `python3-pil` | 画界面 |
| `python3-numpy` | RGB565 转换，没有就慢 27 倍 |
| `fonts-noto-cjk` | 中文字体，缺了是方块 |
| `mpv` / `ffmpeg` | 听歌、看视频 |
| `cifs-utils` / `nfs-common` | SMB / NFS 挂载 |
| `sshfs` | SFTP 挂载（用户态，不需要 root） |
| `curlftpfs` / `davfs2` | FTP / 群晖 WebDAV 挂载 |
| `python3-fuse` | 群晖 DSM（File Station API）用户态 FUSE 挂载 |
| `video`、`input` 组 | `/dev/fb0`、`/dev/input/event*` |

上机第一条命令，先确认环境：

```bash
zerofilmz --probe
```

它会打印：framebuffer 分辨率 / 位深 / 是否用 mmap、渲染与打包耗时、字体和键盘找没找到。

**什么时候才值得改用 C++/LVGL**：要做 60fps 动画、缩略图墙，或者要把内存压到极低。
目前这些交互（翻列表、看照片、听歌）Python 完全够用。

---

## 3. 设备上安装

设备到手、开好 SSH 之后：

```bash
# 1) 把整个目录 scp 上去
scp -r ZeroFilmz pi@<设备IP>:~/

# 2) 装应用（会 apt 装 python3-pil、cifs-utils、fonts-noto-cjk、mpv、ffmpeg）
ssh pi@<设备IP>
cd ~/ZeroFilmz && sudo ./install.sh

# 3) 顺便配好 NAS 自动挂载（IP、SMB 用户名，然后输密码）
sudo ./install.sh --nas 192.168.1.111 Abbbel
```

装完 **退出登录再登入**（让 `video` / `input` 组生效），HOME 里会出现「ZeroFilmz」。
命令行直接跑：`zerofilmz`。

### 挂载点约定

`--nas` 会把这几个共享挂到 `~/nas/*`，写进 `/etc/fstab`（`nofail` + 自动挂载，NAS 关机不会卡开机）：

| 共享 | 挂载点 |
|---|---|
| `video` | `~/nas/video` |
| `music` | `~/nas/music` |
| `Backups` | `~/nas/backups` |
| `Others` | `~/nas/others` |
| `Backups/…/Pictures` | `~/nas/pictures` |

凭据放在 `/etc/cifs-nas.cred`（600 权限）。想改共享，直接编辑 `/etc/fstab` 里 `zerofilmz` 那一段。

---

### 在机器上直接连 NAS（不用命令行）

装好之后不需要碰终端，全部在机器的 320×170 界面里操作：

```
8 菜单  →  网络共享（菜单第 2 项）  →  8 新建  →  选协议
    SMB     Windows / 群晖共享，填「共享名」
    NFS     Linux 原生，填「导出路径」（如 /volume1/video）
    SFTP    走 SSH，填「目录」（绝对路径）；NAS 开着 SSH 就能用，不需要 root
    FTP     老设备、路由器，填「目录」
    群晖    走 WebDAV，需在 DSM 里装 WebDAV Server
→ 再逐个字段填地址、账号、密码
→ 8 连接（保存并连接）    7 保存（只存不连）
```

**填表小抄**：光标默认停在「地址」上（名称可以留空，会用地址自动命名）。
在表单页**直接敲字符就会弹出输入框**并把该字符带进去，不用先按 Enter；
`Backspace` 清空当前字段；`F/X`（↑↓）换字段。

> 电脑模拟器里只能**配置**连接，挂不上盘（没有 `zerofilmz-smb-mount`、也没有 root）。
> 按 8 会提示「配置已保存；真挂载要在机器上」，这是正常的，不是报错。

连上之后会**自动跳进那个目录**，同时它会出现在 `Tab` 的「存储位置」列表里，
和本机目录一样浏览、预览、下载。

**各协议的字段**

| 类型 | 必填 | 说明 |
|---|---|---|
| SMB | 地址、共享名、用户、密码 | 端口固定 445；群晖也能用（控制面板开 SMB） |
| NFS | 地址、导出路径、版本(3/4) | **不需要账号**，靠 NAS 端按 IP 授权；路径要写绝对路径 |
| SFTP | 地址、用户、密码 | 端口默认 22；目录填绝对路径，留空是登录后的家目录；**不需要 root** |
| FTP | 地址、端口、用户、密码 | 端口默认 21；目录可留空表示根目录 |
| 群晖 | 地址、端口、用户、密码、HTTPS | 端口 5005(HTTP) / 5006(HTTPS)；自签证书已自动信任 |

**列表操作**

| 键 | 作用 |
|---|---|
| `4` | 连接（已连则断开） |
| `6` | 编辑当前连接 |
| `7` | 删除（会先确认，已保存的密码一并删掉） |
| `8` | 新建连接 |
| `Esc` | 返回 |

列表左边的圆点表示状态：**绿色=已挂载**，灰色=没连上。右侧显示实际地址，
协议一眼能分出来：`//host/share`、`host:/export`、`user@host:/path`、`ftp://…`、`https://…`。

**几个前提**

- **NFS**：NAS 端要先建「共享文件夹 → NFS 权限」，允许设备的 IP（群晖默认只允许指定网段）。
  挂载用 `vers=3,nolock`，所以不需要 `rpcbind`/`statd` 也能用
- **SFTP**：设备上要装 `sshfs`（`install.sh` 会装）。走 22 端口，NAS 端**不用改任何配置**，
  也不用 root —— 是这里唯一「协议通用 + 零提权」的选项。首次连接会自动接受主机指纹
  （写进 `~/.ssh/known_hosts`），所以别在不可信的网络上第一次连。
  目录列表比 SMB 慢（每一项都要一次网络往返），翻大目录会有点顿；播放大文件本身没问题
- **FTP**：设备上要装 `curlftpfs`（`install.sh` 会装）。FTP 是**明文协议**，建议只在内网用；
  FTPS（隐式 SSL）目前不支持
- **群晖**：DSM「套件中心」装 **WebDAV Server**，启用后端口一般是 5005/5006。
  群晖自签证书会让 davfs2 拒绝连接，helper 里已经加了 `trust_server_cert`
- 所有挂载都是**只读**（`ro`），避免手滑删掉 NAS 上的东西；要写请用手机/电脑

**实现细节，出问题时能对上号**

- 挂载点固定为 `~/nas/<名称>`，名称里的 `/ \ :` 会被替换成 `_`
- 账号密码保存在 `~/.config/zerofilmz/shares.json`，文件权限 `600`（只有本人可读）
- SMB/NFS/WebDAV 需要 root，用 `/usr/sbin/zerofilmz-smb-mount` 这个小工具，
  `install.sh` 会往 `/etc/sudoers.d/zerofilmz` 写一条免密规则，**只放行安装时那个用户**
  （`.deb` 装的话是所有普通用户，因为包里没法预知是谁）；
  工具自己校验参数（地址/路径/用户名白名单、挂载点必须在 `~/nas` 下），不是提权后门
- FTP 走 `curlftpfs`、SFTP 走 `sshfs`，都是**用户态**挂载，不需要 root，也不进 sudoers。
  sshfs 额外带了 `reconnect` + `ServerAliveInterval`：NAS 休眠或 WiFi 抖一下能自己接回来，
  否则挂载点会变成卸不掉的僵尸进程
- 应用进程本身**从不以 root 运行**：`/usr/bin/zerofilmz` 只是 `exec python3`，
  靠 `video`/`input` 组拿 `/dev/fb0` 和键盘
- 想删掉免密规则：`sudo rm /etc/sudoers.d/zerofilmz`（应用内就连不上 SMB/NFS/WebDAV 了，
  但 SFTP / FTP 照常能用）

> 也可以用 `sudo ./install.sh --nas <IP> <用户>` 一次性把几个固定 SMB 共享挂进 fstab，
> 两种方式可以并存：fstab 的挂载开机就有，应用内加的按需挂载。

## 4. 按键

启动直接进文件列表，默认目录是 **`/home/abbbel`**（配置里第一个存储位置，名字就叫 abbbel）。
菜单页第一项是「回到主页」，随时按它切回 `/home/abbbel`。
**长按 `Esc` 2 秒退出程序**（按住时顶部显示倒计时提示）。

| 键 | 作用 |
|---|---|
| `F` / `X` | 上 / 下（也认方向键）；**首项按 `F` 到最后一项、末项按 `X` 回到第一项**（文件列表、菜单都适用） |
| `Z` / `C` | 列表：左 / 右（上一级 / 进入）、翻页；**菜单：整页上翻 / 下翻** |
| `Enter` | 打开 · 确认 |
| `ESC` / `空格` | 返回 · 上一级（在根目录则打开存储位置列表）；空格在非输入界面等同返回 |
| `4` | 打开；选中 `.deb` 时 = 直接安装 |
| `5` | 上级 |
| `6` | 预览（图片 / 文本）；看文本时 = 下翻一屏；**听歌时 = 暂停/继续** |
| `7` | 下载到本机；看文本时 = 回到开头；**听歌时 = 停止** |
| `8` | 菜单（含「正在播放」入口） |
| `Tab` | 切换存储位置 |
| 字母键 | 跳到以该字母开头的文件 |
| `i` / `o` | 看图时等比放大 / 缩小（0.5 倍一档，1~4 倍，不拉伸、翻页复位） |
| 方向键 / `F` `X` `Z` `C` | 看图放大后：平移画面；未放大时：`F`/`X` 上下一张、`Z`/`C` 翻页 |
| `6`（看图放大后） | 复位缩放和位置 |
| `Esc` / `空格` / `q` | 看视频时：退出播放器回列表（播放器不阻塞主循环） |
| `fn+H` 之类 | 系统级快捷键，应用不管 |

底部那排文字正好对齐机身 **4~8 五个数字键**（x = 49/105/161/217/273），按官方 UI 约定摆的。

---

## 5. 配置

`/opt/zerofilmz/config.json`，改完重启应用生效：

```json
{
  "roots": [
    { "name": "abbbel", "path": "/home/abbbel" },
    { "name": "本机", "path": "~" }
  ],
  "appearance": "dark",
  "download_dir": "~/Downloads",
  "player": "",
  "fb": { "dev": "/dev/fb0", "bits": 0, "byteorder": "bgra" }
}
```

- `appearance`：`dark`（默认）/ `light`，两套都是系统内置的 Naive UI 色板。
- `player`：视频播放命令模板，`{file}` 会被替换成路径。
  留空则自动用 `mpv --vo=drm --hwdec=auto`，没有 mpv 退化到 `ffplay -fs`。
- `audio_volume`：`ffplay` 兜底时的音量（0–100，默认 60）。mpv 走系统音量。
- `audio_mute`：`true` 时静音启动（测试用）。
- `mpv_path` / `ffplay_path` / `ffprobe_path`：留空自动找，查找顺序是
  **配置值 → 系统 PATH → 项目旁边的 `tools/mpv/` 等目录**。
  所以电脑上不装 mpv 也能用：把便携版解压到 `D://CardputerZero//tools//mpv//` 就行，
  不用改系统环境变量；设备上 `apt install mpv` 后自动命中 PATH。
- `fb.bits`：0 = 自动探测；画面颜色不对时试 `16` 或 `32`。
- `fb.byteorder`：32bpp 下发色偏蓝/偏红就换 `rgba`。

---

## 6. 在电脑上真跑一遍（外观和 template_app 一样）

先把话说明白：**`template_app` 没法加载这个程序**。它是官方 Template 的 C++/LVGL 模拟器，
只能跑 LVGL 应用；我们这个是纯 Python 写 `/dev/fb0`，两者不是一套东西。

但它的**机身外壳图是公开的**（`assets/images/cp0-dark-simulator.png`，630×405，屏幕位在 155,21），
`sim.py` 直接复用同一张外壳、同一套键位坐标（11 列 × 4 行，键 50×47，步长 57×49），
所以**窗口长得和 template_app 一模一样，屏幕里跑的是我们自己的程序**。

```bash
python -m pip install pygame-ce   # 装一次就行（旧版 Python 也可用 pip install pygame）
python sim.py               # 630×405 机身 + 键盘，屏幕里是 ZeroFilmz
python sim.py D:\photos     # 指定起始目录
python sim.py --plain       # 只要 320×170 屏幕（放大 2 倍），不要外壳
python sim.py --appearance light
```

Windows 上直接**双击 `run-sim.bat`**，或把文件夹拖到它上面。
`run-sim.bat` 会自己找装了 pygame 的 Python（本机可能有多个），
一个都没有就自动 `pip install pygame-ce`，所以换 Python 版本也不会再“双击打不开”。

> 装的是 `pygame-ce`（社区版）而不是 `pygame`：Python 3.14 起只有它提供预编译包。
> 两者 `import pygame` 完全一样，代码不用改。

**两种操作方式都行**
- **鼠标点机身键盘**：按下的键会高亮（和官方模拟器一样）
- **电脑键盘**：F/X 或 ↑↓ 上下，Z/C 或 ←→ 左右，`4`~`8` 五个动作，Enter/Esc/Tab，字母跳转
- `Ctrl+Q` 退出，`F12` 把当前画面存成 `preview/sim-shot-N.png`

| 键 | 作用 |
|---|---|
| `4` / `5` | 打开 / 上级 |
| `6` / `7` | 预览 / 下载 |
| `8` | 菜单（含「正在播放」入口） |
| `Tab` | 切换存储位置 |

标题栏右侧的 WiFi / 电量在电脑上默认是**模拟值**（和机身一致），加 `--real-status`
显示本机真实值（没有传感器时只显示时间）。

不方便手动点时，可以脚本回放逐帧存图：

```bash
python sim.py D:\photos --script "8,5,x,x,4,5" --shots preview/sim
```

---

## 7. 在电脑上改界面（不用设备）

```bash
pip install pillow
python preview.py        # 把每个界面渲染成 preview/*.png（2x 目录是放大两倍便于看细节）
python smoke.py          # 全流程冒烟：进出目录、预览、重命名、删除、下载…
```

`preview.py` 会自己造一份假数据（`.demo/`），改 `fm/render.py` 后重跑就能看到效果。
界面代码是「状态 → 一张 PIL 图」，所以电脑上和设备上长得完全一样。

---

## 8. 打包上架（可选）

```bash
./build-deb.sh                      # 在 Debian/树莓派/WSL 上跑，产出 dist/zerofilmz_0.2.8_arm64.deb
```

不想开设备也行：`.github/workflows/build-deb.yml` 会在 push 到 `main` 后自动在
Ubuntu 上跑 `build-deb.sh`，产物 `zerofilmz-deb` 作为 Actions artifact 上传；
推 `v*` tag 时还会把 deb 和 `.sha256` 挂到 Release。

包结构按官方要求：

```
usr/bin/zerofilmz
opt/zerofilmz/{main.py,fm/,config.json}
usr/share/APPLaunch/applications/zerofilmz.desktop
usr/share/APPLaunch/share/images/zerofilmz.png
```

上架材料都齐了（`app-builder.json`、`packaging/icon.png`、`assets/images/` 下三张 320×170 截图），
只差真机演示视频和 GitHub 登录 —— 完整流程和门户的坑见 `PUBLISH.md`。

---

## 9. 代码结构

```
main.py            入口：解析参数、挑显示后端、起主循环
fm/config.py       配置合并 + 字体查找（正文/中黑/图标三套）
fm/theme.py        视觉规范：Naive UI 色板、版式常量、Phosphor 图标码位
fm/status.py       读电量与 WiFi（标题栏右侧那三个），没有就自动不显示
fm/smb.py          SMB 连接配置（shares.json）+ 调 helper 挂载/卸载
fm/fsmodel.py      扫目录、排序、大小格式化、复制/删除
fm/keys.py         evdev 键盘映射（Linux keycode → 逻辑键）+ 脚本回放
fm/display.py      /dev/fb0 写像素（RGB565/32bpp，mmap 写入，避免短写）
fm/render.py       所有界面绘制（320×170，小字走 3 倍超采样，图标按墨迹居中）
fm/app.py          状态机：浏览 / 菜单 / 对话框 / 预览 / 文本 / 进度 / 网络共享
sim.py             电脑端运行器（320×170 窗口 + 键盘，pygame）
run-sim.bat        双击启动上面那个运行器
preview.py         电脑端渲染预览图（静态图）
smoke.py           无设备冒烟测试
assets/fonts/      Phosphor-Fill.ttf（图标，MIT）+ 许可证
assets/icon*.png   应用图标（同色板生成：256 / 128 / 512）
assets/images/     商店截图（320×170，正好是屏幕分辨率）
packaging/icon.png                 商店用图标（256，官方文档指定的路径）
packaging/zerofilmz-smb-mount        挂载小工具（root 运行，参数由它自己校验）
packaging/zerofilmz-deb-install      侧载小工具（root 运行，只认 arm64 的 deb）
packaging/zerofilmz.sudoers  只放行上面两个命令的免密规则
packaging/zerofilmz.desktop    APPLaunch 桌面入口
app-builder.json   商店元数据（包名 / 分类 / 权限 / 分享码）
PUBLISH.md         上架流程与门户踩坑记录
tools/             check-portal.py（本地跑门户校验）、precheck-store.py（文案截图预检）、
                   dpkg-deb.py/.exe（纯 Python 的 dpkg-deb 只读替代，给 czdev 用）
```

改配色 / 改版式只动 `fm/theme.py`，界面代码不用碰。

### 两个踩过的坑

1. **小字号中文被切头**：FreeType 在 9~12px 对 CJK 做网格对齐时会把字顶切掉一行。
   现在所有文字都按 3 倍尺寸渲染再 LANCZOS 缩回，并按 `(文本, 字号)` 缓存字形位图。
2. **`Image.blend` 会返回新图**：弹窗压暗背景时如果继续往旧图上画，文字就“消失”了。
   `Renderer.dim()` 改成就地 paste。

---

MIT. 图标与截图见 `assets/`、`preview/`。
