#!/usr/bin/env bash
# ZeroFilmz · 设备安装脚本
#
#   sudo ./install.sh                      只装应用
#   sudo ./install.sh --nas <IP> <用户>    顺便把 NAS 共享挂到 ~/nas/*
#   sudo ./install.sh --uninstall          卸载
#
# 目标系统：CardputerZero 出厂镜像（Debian Trixie arm64，无 X/Wayland）
set -euo pipefail

APP_DIR="/opt/zerofilmz"
BIN="/usr/bin/zerofilmz"
DESKTOP_DIR="/usr/share/APPLaunch/applications"
ICON_DIR="/usr/share/APPLaunch/share/images"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[!]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 sudo 运行"

# 装给谁：sudo 调用的那个用户。sudoers 里会写死这个用户名，
# 所以先确认它真存在，否则装完应用连不上共享还查不出原因。
REAL_USER="${SUDO_USER:-$(logname 2>/dev/null || echo "")}"
if [ -z "$REAL_USER" ] || ! getent passwd "$REAL_USER" >/dev/null 2>&1; then
    die "认不出当前登录用户。请用普通账号执行 sudo ./install.sh（不要先 su 成 root 再跑）"
fi
REAL_HOME="$(getent passwd "$REAL_USER" | cut -d: -f6)"
[ -n "$REAL_HOME" ] || die "取不到 $REAL_USER 的家目录"

# ---------------------------------------------------------------- 旧版（cpz-fileman）

# 改名前叫 cpz-fileman / nas-files，装过的人不能出现「两个一样的应用」
OLD_PKG="nas-files"
OLD_APP_DIR="/opt/cpz-fileman"
OLD_BIN="/usr/bin/cpz-fileman"
OLD_DESKTOP="$DESKTOP_DIR/nas-files.desktop"
OLD_ICON="$ICON_DIR/nas-files.png"
OLD_SUDOERS="/etc/sudoers.d/cpz-fileman"
OLD_HELPERS=(/usr/sbin/cpz-smb-mount /usr/sbin/cpz-deb-install)

have_old() {
    [ -d "$OLD_APP_DIR" ] || [ -f "$OLD_BIN" ] || [ -f "$OLD_SUDOERS" ] || \
        [ -f "$OLD_DESKTOP" ] || dpkg -s "$OLD_PKG" >/dev/null 2>&1
}

remove_old_files() {
    # 旧版是 deb 装的：先让 dpkg 忘掉它，否则会一直显示 installed
    if dpkg -s "$OLD_PKG" >/dev/null 2>&1; then
        dpkg --purge "$OLD_PKG" >/dev/null 2>&1 || true
    fi
    rm -f "$OLD_BIN" "$OLD_DESKTOP" "$OLD_ICON" "$OLD_SUDOERS" "${OLD_HELPERS[@]}"
    rm -rf "$OLD_APP_DIR"
}

migrate_old() {
    have_old || return 0
    say "检测到旧版 cpz-fileman，正在迁移"
    remove_old_files
    # 连接配置里有 NAS 密码（600），必须搬过去而不是让用户重填
    if [ -d "$REAL_HOME/.config/cpz-fileman" ] && [ ! -d "$REAL_HOME/.config/zerofilmz" ]; then
        mv "$REAL_HOME/.config/cpz-fileman" "$REAL_HOME/.config/zerofilmz"
        chown -R "$REAL_USER:$REAL_USER" "$REAL_HOME/.config/zerofilmz" 2>/dev/null || true
    fi
    # fstab 里那段自动生成的标记，改个名以后不会重复追加
    if [ -f /etc/fstab ]; then
        sed -i 's/# --- cpz-fileman NAS 挂载/# --- zerofilmz NAS 挂载/;
                s/# --- end cpz-fileman ---/# --- end zerofilmz ---/' /etc/fstab 2>/dev/null || true
    fi
    say "迁移完成（~/nas 下的挂载点和数据没动）"
}

if [ "${1:-}" = "--uninstall" ]; then
    say "卸载应用"
    rm -f "$BIN" "$DESKTOP_DIR/zerofilmz.desktop" "$ICON_DIR/zerofilmz.png"
    rm -f /usr/sbin/zerofilmz-smb-mount /usr/sbin/zerofilmz-deb-install /etc/sudoers.d/zerofilmz
    rm -rf "$APP_DIR"
    remove_old_files          # 顺手把改名前那份也清干净
    say "已卸载（~/nas 下的挂载点和数据未动）"
    exit 0
fi

migrate_old

# ---------------------------------------------------------------- 依赖

say "安装依赖（PIL/numpy、cifs/nfs/sshfs/ftp/webdav 挂载、中文字体、mpv+ffmpeg）"
apt-get update -qq || true
# davfs2 安装时会问「是否允许普通用户挂载」，我们用 root 挂载，直接跳过交互
export DEBIAN_FRONTEND=noninteractive
apt-get install -y --no-install-recommends \
    python3-pil python3-numpy python3-fuse \
    cifs-utils nfs-common sshfs curlftpfs davfs2 fuse3 \
    fonts-noto-cjk mpv ffmpeg alsa-utils || \
    die "依赖安装失败，先确认 apt 源可用"

# 群晖 WebDAV 常见：自签证书 + 不要文件锁
if [ -f /etc/davfs2/davfs2.conf ]; then
    sed -i 's/^#\? *use_locks .*/use_locks 0/' /etc/davfs2/davfs2.conf 2>/dev/null || true
fi

# ---------------------------------------------------------------- 主程序

say "复制程序到 $APP_DIR"
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR"
cp -r "$HERE/fm" "$HERE/assets" "$HERE/packaging" "$HERE/main.py" "$HERE/config.json" "$APP_DIR/"
rm -rf "$APP_DIR/assets/sim"          # 外壳图只在电脑端模拟器用
find "$APP_DIR" -name '__pycache__' -type d -prune -exec rm -rf {} +

say "写入启动器 $BIN"
cat > "$BIN" <<'EOF'
#!/bin/sh
exec /usr/bin/python3 /opt/zerofilmz/main.py "$@"
EOF
chmod 755 "$BIN"

# ---------------------------------------------------------------- SMB 挂载组件

say "安装 SMB 挂载组件（应用内填 IP/账号/密码就能连）"
install -m 755 "$HERE/packaging/zerofilmz-smb-mount" /usr/sbin/zerofilmz-smb-mount

say "安装 .deb 侧载组件（NAS 里选中 deb → 8 → 安装到本机）"
install -m 755 "$HERE/packaging/zerofilmz-deb-install" /usr/sbin/zerofilmz-deb-install

SUDOERS=/etc/sudoers.d/zerofilmz
say "安装 sudoers 白名单（只放行 $REAL_USER）"
TMP_SUDOERS="$(mktemp)"
sed "s|@ZF_USER@|$REAL_USER|g" "$HERE/packaging/zerofilmz.sudoers" > "$TMP_SUDOERS"
if grep -q "@ZF_USER@" "$TMP_SUDOERS"; then
    rm -f "$TMP_SUDOERS"
    die "sudoers 模板替换失败（模板里还有 @ZF_USER@）"
fi
install -m 440 "$TMP_SUDOERS" "$SUDOERS"
rm -f "$TMP_SUDOERS"
chown root:root "$SUDOERS"

if command -v visudo >/dev/null 2>&1; then
    if ! visudo -c -f "$SUDOERS" >/dev/null 2>&1; then
        rm -f "$SUDOERS"
        printf '\033[1;33m[!]\033[0m sudoers 校验失败，已回滚（应用内连不上共享）\n'
    fi
else
    printf '\033[1;33m[!]\033[0m 系统没有 visudo，跳过校验\n'
fi

# ---------------------------------------------------------------- 桌面入口

say "注册到 APPLaunch 主页"
mkdir -p "$DESKTOP_DIR" "$ICON_DIR"
cat > "$DESKTOP_DIR/zerofilmz.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=ZeroFilmz
Name[zh_CN]=ZeroFilmz
Comment=Browse media on your NAS
Comment[zh_CN]=浏览 NAS 上的媒体文件
Exec=/usr/bin/zerofilmz
Icon=share/images/zerofilmz.png
Terminal=false
Categories=System;Utility;
EOF

if [ -f "$HERE/assets/icon.png" ]; then
    cp "$HERE/assets/icon.png" "$ICON_DIR/zerofilmz.png"
fi

# ---------------------------------------------------------------- 权限

# /dev/fb0 属于 video 组，/dev/input/event* 属于 input 组
say "把 $REAL_USER 加入 video / input 组（重新登录后生效）"
usermod -aG video "$REAL_USER" 2>/dev/null || true
usermod -aG input "$REAL_USER" 2>/dev/null || true

# ---------------------------------------------------------------- NAS 挂载

if [ "${1:-}" = "--nas" ]; then
    NAS_IP="${2:-}"
    NAS_USER="${3:-}"
    [ -n "$NAS_IP" ] && [ -n "$NAS_USER" ] || die "用法：--nas <IP> <用户>"

    printf 'NAS 密码（%s@%s）：' "$NAS_USER" "$NAS_IP"
    read -rs NAS_PASS
    echo

    CRED="/etc/cifs-nas.cred"
    printf 'username=%s\npassword=%s\n' "$NAS_USER" "$NAS_PASS" > "$CRED"
    chmod 600 "$CRED"

    say "配置 fstab 自动挂载"
    cp /etc/fstab "/etc/fstab.bak.$(date +%s)"
    {
        echo "# --- zerofilmz NAS 挂载（自动生成）---"
        while IFS='|' read -r share dest; do
            [ -n "${share:-}" ] || continue
            mkdir -p "$dest"
            chown "$REAL_USER:$REAL_USER" "$dest" 2>/dev/null || true
            esc_share="${share// /\\040}"
            esc_dest="${dest// /\\040}"
            printf '//%s/%s %s cifs credentials=%s,vers=3.0,uid=%s,gid=%s,iocharset=utf8,nofail,x-systemd.automount 0 0\n' \
                "$NAS_IP" "$esc_share" "$esc_dest" "$CRED" \
                "$(id -u "$REAL_USER")" "$(id -g "$REAL_USER")"
        done <<MOUNTS
video|$REAL_HOME/nas/video
music|$REAL_HOME/nas/music
Backups|$REAL_HOME/nas/backups
Others|$REAL_HOME/nas/others
Backups/Abbbel/SPV（Sound，Pictures and Video）/Pictures|$REAL_HOME/nas/pictures
MOUNTS
        echo "# --- end zerofilmz ---"
    } >> /etc/fstab

    say "立即挂载一次"
    systemctl daemon-reload || true
    mount -a 2>/dev/null || true
    if ls "$REAL_HOME/nas/video" >/dev/null 2>&1; then
        say "挂载成功：$REAL_HOME/nas/video"
    else
        printf '\033[1;33m[!]\033[0m 挂载没成功，检查 NAS 是否开了 SMB、共享名是否正确\n'
    fi
fi

# ---------------------------------------------------------------- 完成

cat <<EOF

  装好了。设备上：

    1. 退出登录再登入（让 video/input 组生效），或直接重启
    2. HOME 里应出现「ZeroFilmz」
    3. 命令行也可以直接跑：zerofilmz

  连 NAS：应用里按 8 →「网络共享」→ 8 新建 → 选协议
          （SMB / NFS / SFTP / FTP / 群晖）
          再填地址、共享名或路径、账号密码，最后按 8 连接
          SFTP 走 sshfs，纯用户态：不需要 sudo，也不需要这台机器放行任何东西，
          只要 NAS 开着 SSH 就能用（路径填绝对路径，如 /volume1/video）
          （也可以在命令行用 install.sh --nas 预先挂好 SMB）
  装自己的 app：把 .deb 丢到 NAS，应用里选中它按 8 →「安装到本机」
          （走 sudo 免密调 /usr/sbin/zerofilmz-deb-install，只认 arm64/all 的包）
  配置文件：$APP_DIR/config.json（改完重启应用生效）
  存储位置：在 config.json 的 roots 里加/改，指向 ~/nas/xxx 或本机目录

EOF
