#!/usr/bin/env bash
# 打 .deb（在 Debian/树莓派/WSL 上跑，Windows 原生不行）
#   ./build-deb.sh          产出 dist/zerofilmz_0.2.3_arm64.deb
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# 版本号单一来源 fm/version.py；环境变量 VERSION 可覆盖
VERSION="${VERSION:-$(python3 -c 'import sys; sys.path.insert(0,"'"$HERE"'/fm"); from version import APP_VERSION; print(APP_VERSION)' 2>/dev/null || echo 0.2.3)}"
ARCH="${ARCH:-arm64}"
NAME="zerofilmz"
STAGE="$HERE/build/$NAME"
DIST="$HERE/dist"

command -v dpkg-deb >/dev/null || {
    echo "需要真的 dpkg-deb：在设备上跑，或用 AppBuilder 的 GitHub Actions。"
    echo "（tools/dpkg-deb.py 是纯 Python 的只读实现，供 czdev 读包用，不会打包）"
    exit 1
}
[ -f "$HERE/assets/icon.png" ] || python3 "$HERE/make_assets.py"

rm -rf "$STAGE"
mkdir -p "$STAGE/DEBIAN" \
         "$STAGE/opt/zerofilmz" \
         "$STAGE/usr/bin" \
         "$STAGE/usr/sbin" \
         "$STAGE/etc/sudoers.d" \
         "$STAGE/usr/share/APPLaunch/applications" \
         "$STAGE/usr/share/APPLaunch/share/images"

cp -r "$HERE/fm" "$HERE/assets" "$HERE/packaging" "$HERE/main.py" "$HERE/config.json" "$STAGE/opt/zerofilmz/"
find "$STAGE" -name '__pycache__' -type d -prune -exec rm -rf {} +

cat > "$STAGE/usr/bin/zerofilmz" <<'EOF'
#!/bin/sh
exec /usr/bin/python3 /opt/zerofilmz/main.py "$@"
EOF
chmod 755 "$STAGE/usr/bin/zerofilmz"

# SMB 挂载组件（应用内填地址/账号/密码即可连接）
install -m 755 "$HERE/packaging/zerofilmz-smb-mount" "$STAGE/usr/sbin/zerofilmz-smb-mount"
# .deb 侧载组件（NAS 里选中安装包直接装到本机）
install -m 755 "$HERE/packaging/zerofilmz-deb-install" "$STAGE/usr/sbin/zerofilmz-deb-install"
# sudoers 是模板：包不知道最终装给谁，交给 postinst 按实际用户生成
mkdir -p "$STAGE/usr/share/zerofilmz"
install -m 644 "$HERE/packaging/zerofilmz.sudoers" "$STAGE/usr/share/zerofilmz/zerofilmz.sudoers.tmpl"

cp "$HERE/packaging/zerofilmz.desktop" "$STAGE/usr/share/APPLaunch/applications/"
cp "$HERE/assets/icon.png" "$STAGE/usr/share/APPLaunch/share/images/zerofilmz.png"

cat > "$STAGE/DEBIAN/control" <<EOF
Package: $NAME
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Depends: python3, python3-pil, python3-numpy, cifs-utils, python3-fuse
Recommends: nfs-common, sshfs, curlftpfs, davfs2, mpv, ffmpeg, fuse3
Conflicts: nas-files
Replaces: nas-files
Maintainer: abbbel <abbbel@local>
Description: ZeroFilmz - NAS media browser for CardputerZero
 Native fbdev browser for SMB/NFS/SFTP/FTP/WebDAV shares: photo viewer,
 video via mpv, music playlist, text preview, .deb sideload.
 Keyboard driven, drawn straight to /dev/fb0.
EOF

# 改名前叫 cpz-fileman / nas-files：装新包时顺手把旧残留和旧配置收拾掉
cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/bash
set -u

# 旧的连接配置（里面有 NAS 密码）搬到新目录
for h in /home/*; do
    [ -d "$h" ] || continue
    if [ -d "$h/.config/cpz-fileman" ] && [ ! -d "$h/.config/zerofilmz" ]; then
        mv "$h/.config/cpz-fileman" "$h/.config/zerofilmz"
        chown -R "$(stat -c %u:%g "$h")" "$h/.config/zerofilmz" 2>/dev/null || true
    fi
done

# dpkg 只管自己登记过的文件，手工 install.sh 装的残留要单独清
rm -rf /opt/cpz-fileman /usr/bin/cpz-fileman \
       /usr/share/APPLaunch/applications/nas-files.desktop \
       /usr/share/APPLaunch/share/images/nas-files.png \
       /usr/sbin/cpz-smb-mount /usr/sbin/cpz-deb-install \
       /etc/sudoers.d/cpz-fileman 2>/dev/null || true

# fstab 里自动生成那段的老标记
if [ -f /etc/fstab ]; then
    sed -i 's/# --- cpz-fileman NAS 挂载/# --- zerofilmz NAS 挂载/;
            s/# --- end cpz-fileman ---/# --- end zerofilmz ---/' /etc/fstab 2>/dev/null || true
fi

# /dev/fb0 属 video，/dev/input/event* 属 input
NORMAL_USERS="$(getent passwd | awk -F: '$3>=1000 && $3<65000 {print $1}')"
for u in $NORMAL_USERS; do
    usermod -aG video,input "$u" 2>/dev/null || true
done

# sudoers：包里只有模板，这里按实际普通用户生成。
# 只放行 UID>=1000 的普通账号，root 和系统账号一律不写进去。
TMPL=/usr/share/zerofilmz/zerofilmz.sudoers.tmpl
if [ -f "$TMPL" ]; then
    {
        sed '/^@ZF_USER@ /d' "$TMPL"
        for u in $NORMAL_USERS; do
            echo "$u ALL=(root) NOPASSWD: ZF_PHK, ZF_DEB"
        done
    } > /etc/sudoers.d/zerofilmz
    chown root:root /etc/sudoers.d/zerofilmz
    chmod 440 /etc/sudoers.d/zerofilmz
fi

# sudoers 写坏了会让 sudo 直接报错，跟 install.sh 一样校验一次
if command -v visudo >/dev/null 2>&1; then
    visudo -c -f /etc/sudoers.d/zerofilmz >/dev/null 2>&1 || rm -f /etc/sudoers.d/zerofilmz
fi

exit 0
EOF
chmod 755 "$STAGE/DEBIAN/postinst"

# 卸载/升级时要收走 postinst 生成的那个文件（它不是包内登记的）
cat > "$STAGE/DEBIAN/postrm" <<'EOF'
#!/bin/bash
set -u
case "${1:-}" in
    remove|purge|abort-install) rm -f /etc/sudoers.d/zerofilmz ;;
esac
exit 0
EOF
chmod 755 "$STAGE/DEBIAN/postrm"

mkdir -p "$DIST"
dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$DIST/${NAME}_${VERSION}_${ARCH}.deb"
echo "产出：$DIST/${NAME}_${VERSION}_${ARCH}.deb"
