#!/bin/sh
# SPDX-License-Identifier: 0BSD
set -eu
case "$#:$*" in
    0:|1:--wide) ;;
    *) echo 'Usage: picarlink-preview [--wide]' >&2; exit 2 ;;
esac
exec /usr/bin/python3 -I -B /usr/libexec/picarlink/bench/preview.py "$@"
