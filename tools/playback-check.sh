#!/usr/bin/env bash
# ZeroFilmz · 真机播放能力自检
#
# 回答三个问题：
#   1. 这块 SPI 屏的刷新天花板是多少（做视频就撞这个墙）
#   2. 4K 片源能不能实时（ffmpeg 纯解码 speed，<1.0 必卡）
#   3. 无损音频有多少 CPU 余量（speed 越大越稳）
#
# 用法（在 CardputerZero 上）：
#   ./playback-check.sh                              # 只查能力上限
#   ./playback-check.sh --video ~/nas/video/x-4k.mp4 # 加测你的 4K 片
#   ./playback-check.sh --video a.mp4 --audio b.flac
#   ./playback-check.sh --json                       # 机器可读
#
# 除 /tmp 下临时文件外不改任何东西。跑屏幕测速时画面会闪约 2 秒。

set -u

VIDEO=""
AUDIO=""
JSON=0
SKIP_FB=0

while [ $# -gt 0 ]; do
    case "$1" in
        --video)   VIDEO="${2:-}"; shift 2 ;;
        --audio)   AUDIO="${2:-}"; shift 2 ;;
        --json)    JSON=1; shift ;;
        --no-fb)   SKIP_FB=1; shift ;;
        -h|--help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "未知参数: $1（--help 看用法）" >&2; exit 2 ;;
    esac
done

have() { command -v "$1" >/dev/null 2>&1; }
rd()   { [ -r "$1" ] && cat "$1" 2>/dev/null | tr -d '\0' || echo ""; }
hr()   { printf '%s\n' "------------------------------------------------------------"; }
sec()  { printf '\n== %s\n' "$*"; }
kv()   { printf '  %-14s %s\n' "$1" "$2"; }

# 结论收集（最后统一打印）
R_4K="未测"
R_1080="未测"
R_AUDIO="未测"
R_FB="未测"
NOTES=""

add_note() { NOTES="${NOTES}  - $*
"; }

START_TS=$(date +%s)

# ---------------------------------------------------------------- 1. 硬件
sec "1. 硬件 / 系统"

MODEL=$(rd /proc/device-tree/model)
[ -z "$MODEL" ] && MODEL=$(awk -F: '/^Model/{gsub(/^[ \t]+/,"",$2);print $2}' /proc/cpuinfo 2>/dev/null)
ARCH=$(uname -m)
CORES=$(nproc 2>/dev/null || echo "?")
CPUFREQ=$(awk '/^cpu MHz/{printf "%.0f", $4; exit}' /proc/cpuinfo 2>/dev/null)
MEMTOTAL=$(awk '/^MemTotal:/{printf "%.0f", $2/1024}' /proc/meminfo 2>/dev/null)
MEMAVAIL=$(awk '/^MemAvailable:/{printf "%.0f", $2/1024}' /proc/meminfo 2>/dev/null)
KERNEL=$(uname -r)

kv "机型" "${MODEL:-未知}"
kv "架构" "$ARCH  ${CORES} 核"
kv "CPU 主频" "${CPUFREQ:-?} MHz"
kv "内存" "总 ${MEMTOTAL:-?} MB / 可用 ${MEMAVAIL:-?} MB"
kv "内核" "$KERNEL"

if [ "${MEMTOTAL:-0}" -lt 700 ] 2>/dev/null; then
    add_note "内存只有 ${MEMTOTAL}MB：4K 单帧 YUV420 就 12MB，参考帧一多很容易爆缓存"
fi

# ---------------------------------------------------------------- 2. 解码器
sec "2. 硬件解码单元（/dev/video*）"

CODEC_FOUND=""
if ls /sys/class/video4linux/video* >/dev/null 2>&1; then
    for d in /sys/class/video4linux/video*; do
        nm=$(rd "$d/name")
        printf '  %-10s %s\n' "$(basename "$d")" "${nm:-?}"
        case "$nm" in *codec*|*dec*) CODEC_FOUND="yes" ;; esac
    done
else
    echo "  （没有 /dev/video* 节点：这个内核没启用 bcm2835-codec）"
    add_note "没有 V4L2 解码节点 → mpv --hwdec 只能软解"
fi

if have v4l2-ctl; then
    echo
    echo "  H.264 硬解格式："
    for d in /dev/video*; do
        v4l2-ctl -d "$d" --list-formats-out 2>/dev/null | grep -iE "H264|HEVC" | sed "s/^/    $d: /"
    done
fi

echo
echo "  mpv / ffmpeg："
if have mpv; then
    kv "mpv" "$(mpv --version 2>/dev/null | head -1 | cut -c1-60)"
    HWD=$(mpv --hwdec=help 2>&1 | tr -s ' ' | head -20)
    if echo "$HWD" | grep -q v4l2m2m; then
        kv "硬解后端" "v4l2m2m 可用"
    else
        kv "硬解后端" "无 v4l2m2m（--hwdec=auto 会退软解）"
        add_note "mpv 里没有 v4l2m2m 后端 → 视频实际是 CPU 解码"
    fi
    VOS=$(mpv --vo=help 2>&1 | tr -s ' \t' ' ' | grep -oE '(drm|fbdev)' | sort -u | tr '\n' ' ')
    kv "可用 vo" "${VOS:-未知}"
    case "$VOS" in *drm*) ;; *) add_note "mpv 没有 drm vo → ZeroFilmz 第一档 --vo=drm 必然失败并降级" ;; esac
    case "$VOS" in *fbdev*) ;; *) add_note "mpv 也没有 fbdev vo → 视频只剩 ffplay 兜底" ;; esac
else
    kv "mpv" "未安装（sudo apt install mpv）"
    add_note "没装 mpv：ZeroFilmz 只能 ffplay，视频体验会更差"
fi
have ffmpeg  && kv "ffmpeg" "$(ffmpeg -version 2>/dev/null | head -1 | cut -c1-50)"
have ffprobe && kv "ffprobe" "ok"

# ---------------------------------------------------------------- 3. 显示输出
sec "3. 显示输出通路"

DRM="no"
if [ -d /dev/dri ]; then
    DRM="yes"
    kv "/dev/dri" "$(ls /dev/dri 2>/dev/null | tr '\n' ' ')"
else
    kv "/dev/dri" "不存在（无 KMS/DRM）"
    add_note "没有 /dev/dri → mpv 的 --vo=drm 直接不可用，实际走 fbdev"
fi

FB=/dev/fb0
FB_W=0; FB_H=0; FB_BPP=0
if [ -e "$FB" ]; then
    VS=$(rd /sys/class/graphics/fb0/virtual_size)
    FB_W=${VS%,*}; FB_H=${VS#*,}
    FB_BPP=$(rd /sys/class/graphics/fb0/bits_per_pixel)
    kv "framebuffer" "${FB}  ${FB_W}x${FB_H} @ ${FB_BPP}bpp"
    kv "stride" "$(rd /sys/class/graphics/fb0/stride) 字节"
    [ -r /sys/class/graphics/fb0/fps ] && kv "驱动报告 fps" "$(rd /sys/class/graphics/fb0/fps)"
else
    kv "framebuffer" "没有 $FB"
fi

echo
echo "  SPI 总线（决定屏幕刷新上限）："
dmesg 2>/dev/null | grep -iE "spi.*(MHz|Hz)|fb_st7789|fbtft|st7789" | tail -6 | sed 's/^/    /' || echo "    （dmesg 无权限或不含相关行）"

# ---------------------------------------------------------------- 4. 屏幕刷新实测
sec "4. 屏幕刷新上限实测（往 fb0 连续写帧）"

if [ "$SKIP_FB" = "1" ]; then
    echo "  （--no-fb 跳过）"
elif [ ! -e "$FB" ] || [ "$FB_W" = "0" ]; then
    echo "  跳过：拿不到 fb 参数"
else
    echo "  画面会闪约 2 秒，属正常。"
    FB_RES=$(python3 - "$FB" "$FB_W" "$FB_H" "$FB_BPP" <<'PY' 2>&1
import mmap, os, sys, time
fb, w, h, bpp = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
n = w * h * bpp // 8
try:
    fd = os.open(fb, os.O_RDWR)
except OSError as e:
    print("ERR open %s" % e); sys.exit()
try:
    mm = mmap.mmap(fd, n, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
except Exception as e:
    print("ERR mmap %s" % e); os.close(fd); sys.exit()

pat = (b"\x00\x00\x00\x00" if bpp == 32 else b"\x00\x00") * (n // (4 if bpp == 32 else 2))
FRAMES = 30
mm[:] = pat
t0 = time.time()
for i in range(FRAMES):
    # 每帧换一个亮度，确保真的写进 SPI 而不是被缓存吞掉
    v = (i * 8 % 256)
    if bpp == 16:
        px = bytes([0, (v >> 3) & 0x1f])       # RGB565 绿色位
    else:
        px = bytes([v, v, v, 0])
    mm[:] = px * (n // len(px))
    mm.flush()
dt = time.time() - t0
print("%.1f %.2f %d" % (FRAMES / dt if dt > 0 else 0, dt, n))
mm.close(); os.close(fd)
PY
)
    if echo "$FB_RES" | grep -q '^ERR'; then
        kv "结果" "$FB_RES"
        add_note "fb0 写入失败（权限？需要以拥有 fb0 的用户跑）"
    else
        FPS=$(echo "$FB_RES" | awk '{print $1}')
        DT=$(echo "$FB_RES" | awk '{print $2}')
        BYTES=$(echo "$FB_RES" | awk '{print $3}')
        kv "写帧速率" "${FPS} fps（${DT}s 写 30 帧，每帧 ${BYTES} 字节）"
        R_FB="${FPS} fps"
        FB_INT=${FPS%.*}
        if [ "${FB_INT:-0}" -ge 25 ]; then
            echo "  → 屏幕本身能跟上 25fps+，这点不构成瓶颈"
        else
            echo "  → 屏幕硬件上限就只有 ${FPS} fps，视频不可能超过这个数"
            add_note "SPI 屏上限 ${FPS} fps：任何视频最多播到 ${FPS} 帧"
        fi
    fi
fi

# ---------------------------------------------------------------- 5. 视频实测
sec "5. 视频解码实测"

probe_video() {
    ffprobe -v error -select_streams v:0 \
        -show_entries stream=codec_name,profile,width,height,pix_fmt,r_frame_rate,bit_rate \
        -of default=nw=1 "$1" 2>/dev/null | tr '\n' ' '
}

bench_video() {
    # 纯解码吞吐：不落到任何 vo，只算「解码+解封装」够不够实时
    ffmpeg -hide_banner -nostdin -benchmark -i "$1" -an -f null - 2>&1 \
        | sed -n 's/.*speed= *\([0-9.]*\)x.*/\1/p' | tail -1
}

if [ -n "$VIDEO" ] && [ -f "$VIDEO" ]; then
    INFO=$(probe_video "$VIDEO")
    W=$(echo "$INFO" | tr ' ' '\n' | sed -n 's/^width=//p')
    H=$(echo "$INFO" | tr ' ' '\n' | sed -n 's/^height=//p')
    CODEC=$(echo "$INFO" | tr ' ' '\n' | sed -n 's/^codec_name=//p')
    FPS_SRC=$(echo "$INFO" | tr ' ' '\n' | sed -n 's/^r_frame_rate=//p')
    kv "文件" "$(basename "$VIDEO")"
    kv "规格" "${W}x${H} ${CODEC} ${FPS_SRC}"

    if have ffmpeg; then
        echo "  解码中（跑完整个文件才算准，大文件请耐心等）…"
        SPEED=$(bench_video "$VIDEO")
        if [ -z "$SPEED" ]; then
            kv "解码速度" "测不出来（文件损坏或 ffmpeg 不支持该编码）"
        else
            kv "解码速度" "${SPEED}x 实时"
            S_INT=${SPEED%.*}
            if [ "${S_INT:-0}" -ge 3 ]; then
                echo "  → 解码余量充足"
            elif [ "${S_INT:-0}" -ge 1 ]; then
                echo "  → 刚够实时，没有余量做缩放/渲染，实际播放大概率掉帧"
                add_note "解码只有 ${SPEED}x，扣掉 vo 缩放开销后基本会卡"
            else
                echo "  → 解码都追不上播放，必然卡死"
            fi
            if [ "${W:-0}" -ge 3000 ] 2>/dev/null; then
                R_4K="${SPEED}x"
            elif [ "${W:-0}" -ge 1200 ] 2>/dev/null; then
                R_1080="${SPEED}x"
            fi
        fi

        # mpv 真播 8 秒，读驱动统计的实际 fps
        if have mpv && [ "$SKIP_FB" != "1" ] && [ -e "$FB" ]; then
            echo "  mpv 真播 8 秒（--vo=fbdev，看驱动统计的真实帧率）…"
            timeout 20 mpv --no-config --vo=fbdev --no-terminal --really-quiet \
                --no-audio --length=8 "$VIDEO" >/dev/null 2>&1
            if [ -r /sys/class/graphics/fb0/fps ]; then
                kv "实播 fps" "$(rd /sys/class/graphics/fb0/fps)"
            else
                kv "实播 fps" "驱动没暴露 fps 统计，看播放时的观感"
            fi
        fi
    else
        kv "解码测试" "没装 ffmpeg，跳过"
    fi
else
    echo "  没给 --video，跳过（加 --video /path/x.mp4 就能测）"
    echo "  参考值：本机硬解上限就是 H.264 1080p30，4K 只能软解"
fi

# ---------------------------------------------------------------- 6. 音频实测
sec "6. 音频解码实测"

bench_audio() {
    ffmpeg -hide_banner -nostdin -benchmark -i "$1" -vn -f null - 2>&1 \
        | sed -n 's/.*speed= *\([0-9.]*\)x.*/\1/p' | tail -1
}

# 先造一段 24bit/192kHz FLAC（10 秒，几十 KB，不占内存）
TMPFLAC=/tmp/zfz-check-24-192.flac
if have ffmpeg; then
    ffmpeg -hide_banner -loglevel error -nostdin \
        -f lavfi -i "sine=frequency=440:duration=10:sample_rate=192000" \
        -c:a flac -bits_per_raw_sample 24 -y "$TMPFLAC" >/dev/null 2>&1
    if [ -s "$TMPFLAC" ]; then
        SP=$(bench_audio "$TMPFLAC")
        kv "24bit/192kHz FLAC" "${SP:-?}x 实时"
        if [ -n "${SP:-}" ]; then
            A_INT=${SP%.*}
            if [ "${A_INT:-0}" -ge 5 ]; then
                echo "  → 无损高解析完全够用（CPU 占用约 $((100 / ${A_INT:-1}))%）"
                R_AUDIO="${SP}x（24/192 FLAC）"
            elif [ "${A_INT:-0}" -ge 2 ]; then
                echo "  → 能实时，但余量不多，后台跑别的任务时可能爆音"
                R_AUDIO="勉强 ${SP}x"
            else
                echo "  → 余量太低，会断续"
            fi
        fi
        rm -f "$TMPFLAC"
    fi
else
    echo "  没装 ffmpeg，跳过"
fi

if [ -n "$AUDIO" ] && [ -f "$AUDIO" ]; then
    AINFO=$(ffprobe -v error -select_streams a:0 \
        -show_entries stream=codec_name,sample_rate,channels,bits_per_raw_sample \
        -of default=nw=1 "$AUDIO" 2>/dev/null | tr '\n' ' ')
    kv "文件" "$(basename "$AUDIO")"
    kv "规格" "$AINFO"
    if have ffmpeg; then
        SP=$(bench_audio "$AUDIO")
        kv "解码速度" "${SP:-?}x 实时"
    fi
fi

if have mpv && [ -n "$AUDIO" ] && [ -f "$AUDIO" ]; then
    echo "  mpv 静默解码 5 秒（验证 ZeroFilmz 用的那条路径真能出声）…"
    if timeout 15 mpv --no-config --no-video --ao=null --really-quiet --length=5 "$AUDIO" >/dev/null 2>&1; then
        kv "mpv 播放" "ok"
    else
        kv "mpv 播放" "失败（编解码不支持？）"
    fi
fi

# ---------------------------------------------------------------- 7. 结论
sec "7. 结论"

printf '  %-22s %s\n' "4K 视频"      "${R_4K}"
printf '  %-22s %s\n' "1080p 视频"    "${R_1080}"
printf '  %-22s %s\n' "无损音频"      "${R_AUDIO}"
printf '  %-22s %s\n' "屏幕帧率上限"  "${R_FB}"

if [ -n "$NOTES" ]; then
    echo
    echo "  注意："
    printf '%s' "$NOTES"
fi

END_TS=$(date +%s)
echo
echo "  耗时 $((END_TS - START_TS)) 秒"

if [ "$JSON" = "1" ]; then
    printf '\n---JSON---\n'
    printf '{"model":"%s","arch":"%s","cores":"%s","mem_mb":"%s","fb":"%sx%s@%s","fb_fps":"%s","drm":"%s","video_4k":"%s","video_1080":"%s","audio":"%s","codec_node":"%s","kernel":"%s"}\n' \
        "${MODEL//\"/}" "$ARCH" "$CORES" "${MEMTOTAL:-0}" "$FB_W" "$FB_H" "$FB_BPP" \
        "$R_FB" "$DRM" "$R_4K" "$R_1080" "$R_AUDIO" "$CODEC_FOUND" "$KERNEL"
fi
