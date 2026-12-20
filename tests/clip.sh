#!/bin/sh
# SPDX-License-Identifier: 0BSD
set -eu
fps=${1:-30}
clip=${2:?Pass a private output path}
size=${4:-1280x720}
case "$size" in
  1280x720)
    marks='drawbox=x=580:y=300:w=120:h=120:color=lime:t=fill'
    bitrate=4M ;;
  1920x640)
    marks='drawbox=x=900:y=260:w=120:h=120:color=lime:t=fill,drawbox=x=0:y=0:w=48:h=640:color=cyan:t=fill,drawbox=x=1872:y=0:w=48:h=640:color=yellow:t=fill'
    bitrate=5M ;;
  *)
    if ! printf '%s\n' "$size" | grep -Eq '^[1-9][0-9]{2,3}x[1-9][0-9]{2,3}$'; then
        echo "Expected WxH" >&2
        exit 2
    fi
    w=${size%x*}
    h=${size#*x}
    test "$w" -ge 640 && test "$w" -le 1920 && test "$h" -ge 360 && test "$h" -le 1080 &&
        test "$((w%2+h%2))" -eq 0 || exit 2
    marks='drawbox=x=iw/2-60:y=ih/2-60:w=120:h=120:color=lime:t=fill'
    bitrate=4M ;;
esac
ffmpeg -nostdin -v error -y -f lavfi -i "testsrc2=size=$size:rate=$fps" \
  -f lavfi -i 'aevalsrc=0.24*sin(2*PI*997*t)|0.18*sin(2*PI*1511*t):s=48000' \
  -t "${3:-40}" -vf "$marks" -pix_fmt yuv420p \
  -c:v libx264 -threads 2 -g "$fps" -bf 0 -tune zerolatency -preset ultrafast -b:v "$bitrate" \
  -c:a aac -ac 2 -ar 48000 -b:a 160k -muxdelay 0 -f mpegts "$clip"
