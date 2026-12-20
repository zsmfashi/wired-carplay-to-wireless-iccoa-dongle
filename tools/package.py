#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Package a local Linux ARM64 build. Nothing is installed, enabled or uploaded."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.1.0~alpha1-1"
NAME = f"picarlink_{VERSION}_arm64.deb"
CONTROL = f"""Package: picarlink
Version: {VERSION}
Architecture: arm64
Maintainer: PiCarLink contributors <maintainers@example.invalid>
Section: utils
Priority: optional
Depends: libc6 (>= 2.41), libgcc-s1, python3 (>= 3.11), python3-av (>= 14), python3-numpy, python3-pil, python3-cryptography, fonts-wqy-microhei, fonts-dejavu-core, systemd, hostapd, dnsmasq-base, nftables, iproute2, avahi-daemon, avahi-utils, iw, rfkill, kmod, network-manager
Description: Local wireless ICCOA to wired CarPlay bridge for a dedicated Raspberry Pi 5
 Requires manual USB and network setup on Raspberry Pi OS Lite 64-bit.
 See /usr/share/doc/picarlink/install.md before enabling picarlink.target.
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "build/target/release/rascar-carplay")
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("Run as an ordinary user")
    with args.binary.open("rb") as binary:
        header = binary.read(20)
    if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\xb7\0":
        parser.error("Package needs the Linux AArch64 executable. See tools/build_arm64.sh.")
    subprocess.run([sys.executable, "-B", str(ROOT / "tools/prepare_sender.py"), "--check"], check=True)
    prepared = ROOT / "build/orangecar"
    lib = Path("usr/libexec/picarlink")
    doc = Path("usr/share/doc/picarlink")
    files = {
        lib / "sender": args.binary,
        lib / "bench/carplay_receiver_sim.py": prepared / "tools/bench/carplay_receiver_sim.py",
        Path("usr/sbin/picarlink-status"): ROOT / "box/status.py",
        Path("usr/sbin/picarlink-preview"): ROOT / "hardware/preview.sh",
        Path("usr/sbin/picarlink-configure"): ROOT / "hardware/configure.py",
        doc / "copyright": ROOT / "THIRD_PARTY.md",
        doc / "LICENSE": ROOT / "LICENSE",
        doc / "0BSD.txt": ROOT / "LICENSES/0BSD.txt",
        doc / "LGPL-3.0-only.txt": ROOT / "LICENSES/LGPL-3.0-only.txt",
        doc / "install.md": ROOT / "docs/install.md",
        doc / "orangecar-credits.md": prepared / "THIRD_PARTY.md",
        doc / "70-picarlink.conf.example": ROOT / "hardware/70-picarlink.conf.example",
    }
    for name in (
        "ap.py",
        "radio.py",
        "iccoa.py",
        "logbook.py",
        "media.py",
        "viewport.py",
        "wlan.nft",
        "carlink/__init__.py",
        "carlink/att.py",
        "carlink/discovery.py",
        "carlink/display.py",
        "carlink/pairing.py",
        "carlink/transport.py",
        "carlink/wire.py",
    ):
        files[lib / name] = ROOT / "box" / name
    for name in ("preview.py", "vehicle.py"):
        files[lib / "bench" / name] = ROOT / "bench" / name
    for name in (
        "picarlink.target",
        "picarlink-ap.service",
        "picarlink-car.service",
        "picarlink-log.service",
        "picarlink-radio.service",
    ):
        files[Path("usr/lib/systemd/system") / name] = ROOT / "units" / name
    output = ROOT / "build" / NAME
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as directory:
        tree = Path(directory) / "root"
        (tree / "DEBIAN").mkdir(parents=True)
        (tree / "DEBIAN/control").write_text(CONTROL)
        for rel, source in files.items():
            if source.is_symlink() or not source.is_file():
                raise SystemExit(f"Expected a regular input file for {rel}")
            target = tree / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            target.chmod(0o755 if rel.parent == Path("usr/sbin") or rel == lib / "sender" else 0o644)
        for folder in [tree, *(p for p in tree.rglob("*") if p.is_dir())]:
            folder.chmod(0o755)
        (tree / "DEBIAN/control").chmod(0o644)
        subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(tree), str(output)], check=True)
        unpacked = Path(directory) / "unpacked"
        subprocess.run(["dpkg-deb", "--extract", str(output), str(unpacked)], check=True)
        actual = {p.relative_to(unpacked) for p in unpacked.rglob("*") if p.is_file()}
        if actual != set(files) or any(
            (unpacked / rel).read_bytes() != path.read_bytes() for rel, path in files.items()
        ):
            raise SystemExit("Package verification failed")
    print(f"Verified {len(files)} files. SHA-256 {hashlib.sha256(output.read_bytes()).hexdigest()}  {NAME}")


if __name__ == "__main__":
    main()
