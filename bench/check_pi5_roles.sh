#!/bin/bash
# SPDX-License-Identifier: 0BSD
# Only for an idle Pi 5 with power-only USB-C and independent Ethernet management.
set -euo pipefail
if [ "${1:-}" != --idle-bench ]; then
    echo 'Only run with USB-C disconnected from any host, no active session and Ethernet management. Use --idle-bench.' >&2
    exit 2
fi
test "$(id -u)" = 0
dev=1000480000.usb
udc=/sys/class/udc/$dev
hw=/sys/bus/platform/devices/$dev
role=/sys/class/usb_role/$dev-role-switch/role
overlay=/sys/kernel/config/device-tree/overlays/picarlink-car-host
app=/usr/libexec/picarlink/sender
test -x "$app"
test "$(stat -c %u "$app")" = 0
test -z "$(find "$app" -maxdepth 0 -perm /022 -print)"
test "$(cat "$role")" = device
test "$(cat "$udc/state")" = "not attached"
test "$(cat "$udc/current_speed")" = UNKNOWN
test "$(cat /sys/kernel/config/usb_gadget/carplay/UDC)" = "$dev"
test ! -e "$overlay"
test ! -e /run/picarlink/pairing-code
test "$(cat /sys/class/net/eth0/carrier)" = 1
case "$(findmnt -n -o SOURCE /)" in
    /dev/nvme*n*p*|/dev/mmcblk*p*) ;;
    *) echo 'Use an independent NVMe or microSD boot device' >&2; exit 1 ;;
esac
test "$(readlink -f "$hw/of_node")" = /sys/firmware/devicetree/base/axi/usb@480000
test -d /sys/kernel/config/device-tree/overlays
systemctl is-active --quiet picarlink-car
exec 9>>/run/picarlink/display.lock
flock -n 9
work=$(mktemp -d /run/picarlink/role-test.XXXXXXXX)
child=
# Invoked by the EXIT trap on success and on interrupted tests.
# shellcheck disable=SC2317
restore() {
    set +e
    if test -n "$child"; then
        kill -TERM "$child" 2>/dev/null
        wait "$child" 2>/dev/null
    fi
    if test -d "$overlay" || test ! -e "$udc/state"; then
        PI_BOX_CLEANUP=1 "$app" >/dev/null 2>&1
    fi
    systemctl start picarlink-car
    rm -f "$work/role.log"
    rmdir "$work"
}
trap restore EXIT
systemctl stop picarlink-car
test ! -s "$udc/function" || test -z "$(cat "$udc/function")"
for test_case in normal interrupted; do
    echo "test=$test_case"
    PI_BOX_DWC2_TEST=1 "$app" >"$work/role.log" 2>&1 &
    child=$!
    for _ in {1..90}; do
        if grep -q '^DWCTest host-ready' "$work/role.log"; then break; fi
        if ! kill -0 "$child" 2>/dev/null; then break; fi
        sleep .02
    done
    if ! grep -q '^DWCTest host-ready' "$work/role.log"; then
        grep -A5 '^Error:' "$work/role.log" || true
        exit 1
    fi
    test "$(cat "$role")" = host
    test "$(tr -d '\0' < "$hw/of_node/dr_mode")" = host
    test "$(cat "$overlay/status")" = applied
    test ! -e "$udc"
    hubs=("$hw"/usb[0-9]*)
    test "${#hubs[@]}" -eq 1
    root=${hubs[0]}
    test "$(cat "$root"/power/control)" = on
    test "$(cat "$root"/*-0:1.0/usb*-port1/disable)" = 0
    test "$(cat "$root"/speed)" = 480
    test "$(readlink -f "$root"/*-0:1.0/driver)" = /sys/bus/usb/drivers/hub
    echo "host-only root_hub=480 port=enabled udc=absent"
    if test "$test_case" = interrupted; then
        kill -TERM "$child"
        status=0
        wait "$child" || status=$?
        child=
        test "$status" = 143
        test -e "$overlay"
        PI_BOX_CLEANUP=1 "$app" >/dev/null
    else
        wait "$child"
        child=
        grep -q '^DWCTest peripheral-ready' "$work/role.log"
    fi
    test ! -e "$overlay"
    test "$(tr -d '\0' < "$hw/of_node/dr_mode")" = otg
    test "$(cat "$role")" = device
    test "$(cat "$udc/state")" = 'not attached'
    echo "device restored overlay=absent"
done
systemctl start picarlink-car
for _ in {1..40}; do
    if test -r /sys/kernel/config/usb_gadget/carplay/UDC && test "$(cat /sys/kernel/config/usb_gadget/carplay/UDC)" = "$dev"; then
        echo "production gadget restored"
        exit 0
    fi
    sleep .05
done
exit 1
