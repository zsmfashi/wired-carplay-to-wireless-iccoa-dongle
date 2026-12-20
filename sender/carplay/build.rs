// SPDX-License-Identifier: GPL-3.0-only
// Pi CarLink contributors, adapted for Pi 5 on 2026-12-20.
use std::{env, path::PathBuf, process::Command};

fn main() {
    println!("cargo:rerun-if-changed=pi5-car-host.dts");
    let output = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("pi5-car-host.dtbo");
    let status = Command::new("dtc")
        .args(["-I", "dts", "-O", "dtb", "-@", "-o"])
        .arg(output)
        .arg("pi5-car-host.dts")
        .status()
        .expect("install device-tree-compiler to build the Pi 5 USB overlay");
    assert!(status.success(), "could not compile the Pi 5 USB overlay");
}
