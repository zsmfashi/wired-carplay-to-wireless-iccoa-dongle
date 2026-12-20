#!/bin/bash
# SPDX-License-Identifier: 0BSD
# Run test binaries under qemu-user when building on an x86-64 Debian system.
set -euo pipefail
cd "$(dirname "$0")/.."
test "$(id -u)" -ne 0
export CARGO_TARGET_DIR="$PWD/build/target" CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-1}
export PI_BOX_PROFILE=peugeot-ivi
python3 -B tools/prepare_sender.py --check
target=aarch64-unknown-linux-gnu
if [ "$(uname -m)" != aarch64 ]; then
    command -v aarch64-linux-gnu-gcc >/dev/null
    command -v qemu-aarch64 >/dev/null
    export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=aarch64-linux-gnu-gcc
    export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUNNER="qemu-aarch64 -L /usr/aarch64-linux-gnu"
fi
opts=(--locked --release --manifest-path build/orangecar/Cargo.toml --target "$target")
cargo build "${opts[@]}"
cargo test "${opts[@]}" -- --test-threads=2
python3 -B tools/package.py --binary "$CARGO_TARGET_DIR/$target/release/rascar-carplay"
