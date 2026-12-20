#!/bin/bash
# SPDX-License-Identifier: 0BSD
# Local transport only. Never use the deployed binary or a real pairing database.
set -euo pipefail
exec </dev/null
cd "$(dirname "$0")/.."
case ${1:-quick} in
    unit|quick|full) suite=${1:-quick} ;;
    *) echo "Usage: bash tools/verify.sh [unit|quick|full]" >&2; exit 2 ;;
esac
if [ "$(id -u)" -eq 0 ]; then
    echo "Build and test as an ordinary user." >&2
    exit 2
fi
umask 077
export OPENBLAS_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
export CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-1} CARGO_TARGET_DIR="$PWD/build/target"
export PI_BOX_PROFILE=peugeot-ivi
unset PI_BOX_DEVICE_ID RASCAR_USB_SERIAL RASCAR_USB_SERIAL_STORE RASCAR_WIRE_TRACE PYTHONOPTIMIZE
python3 tools/prepare_sender.py --check
python3 -m unittest discover -s tests
python3 -m unittest discover -s desktop
bash -n bench/check_pi5_roles.sh
sh -n tests/clip.sh
sh -n hardware/preview.sh
dtc -@ -I dts -O dtb -o build/picarlink-otg.dtbo hardware/pi5-otg.dts
cargo build --manifest-path build/orangecar/Cargo.toml --locked --release
cargo test --manifest-path build/orangecar/Cargo.toml --locked --release
if [ "$suite" = unit ]; then exit 0; fi

out=$(mktemp -d "$PWD/build/fixtures.XXXXXXXX")
trap 'rm -f "$out/standard.ts" "$out/wide.ts" "$out/custom.ts"; rmdir "$out"' EXIT
app="$CARGO_TARGET_DIR/release/rascar-carplay"
duration=14
if [ "$suite" = full ]; then duration=39; fi
sh tests/clip.sh 30 "$out/standard.ts" "$duration"
sh tests/clip.sh 30 "$out/wide.ts" 15 1920x640
run_clip() {
    local clip=$1
    shift
    python3 tests/loopback.py --binary "$app" --clip "$out/$clip.ts" --seconds 9 "$@"
}
wide=(--width 1920 --height 640 --pixel-hid --tap-grid)
run_clip standard
run_clip wide "${wide[@]}"
if [ "$suite" = full ]; then
    run_clip standard --hold 22 --burst-ms 80 --end phone
    run_clip standard --hold 18 --pause-all --end media
    run_clip standard "${wide[@]}"
    run_clip standard "${wide[@]}" --two-hid --refuse-wide rtsp
    run_clip standard "${wide[@]}" --two-hid --refuse-wide timeout
    PI_BOX_PROFILE=generic run_clip standard --width 1920 --height 640
    sh tests/clip.sh 30 "$out/custom.ts" 15 1280x480
    PI_BOX_PROFILE=pixels-1280x480 run_clip custom --width 1280 --height 480 --pixel-hid --tap-grid
fi
