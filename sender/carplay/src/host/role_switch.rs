// SPDX-License-Identifier: GPL-3.0-only
// Pi CarLink contributors, adapted for Pi 5 on 2026-12-20.
//! Pi 5 USB-C data role. Do not change power negotiation, VBUS or RP1.
//!
//! BCM2712 reports both session-valid bits even in peripheral mode. In this
//! case dwc2_drd_role_sw_set() skips dwc2_force_mode() but sysfs caches the
//! requested role. Select host mode at DWC2 probe, and verify its root port.
//! The runtime-only property disappears on cleanup or on loss of power.
use anyhow::{Context, Result, ensure};
use serde_json::json;
use std::{
    fs,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

pub const UDC_NAME: &str = "1000480000.usb";
const DEVICE: &str = "/sys/bus/platform/devices/1000480000.usb";
const DRIVER: &str = "/sys/bus/platform/drivers/dwc2";
const NODE: &str = "/sys/firmware/devicetree/base/axi/usb@480000";
const UDC: &str = "/sys/class/udc/1000480000.usb";
const ROLE: &str = "/sys/class/usb_role/1000480000.usb-role-switch/role";
const OVERLAY: &str = "/sys/kernel/config/device-tree/overlays/picarlink-car-host";
const DTBO: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/pi5-car-host.dtbo"));

pub struct RoleSwitch;

fn root_hub(controller: &Path) -> Result<(PathBuf, PathBuf)> {
    for item in fs::read_dir(controller)? {
        let item = item?;
        let name = item.file_name();
        let Some(bus) = name
            .to_str()
            .and_then(|s| s.strip_prefix("usb"))
            .and_then(|s| s.parse::<u16>().ok())
        else {
            continue;
        };
        let root = item.path();
        let hub = root.join(format!("{bus}-0:1.0"));
        let port = hub.join(format!("usb{bus}-port1"));
        if hub.join("driver").exists() && port.join("disable").exists() {
            return Ok((root, port));
        }
    }
    anyhow::bail!("DWC2 root port is not present")
}

pub fn set_role(role: &str) -> Result<()> {
    let device = Path::new(DEVICE);
    let driver = Path::new(DRIVER);
    let node = Path::new(NODE);
    let overlay = Path::new(OVERLAY);
    let udc = Path::new(UDC);
    let start = Instant::now();
    ensure!(matches!(role, "host" | "device"), "unknown USB role");
    ensure!(
        device.join("of_node").canonicalize()? == node,
        "unexpected DWC2 device"
    );
    ensure!(
        fs::read(node.join("role-switch-default-mode"))? == b"peripheral\0",
        "unexpected Pi USB boot configuration"
    );
    let bound = device.join("driver").try_exists()?;
    if bound {
        ensure!(
            device.join("driver").canonicalize()? == driver,
            "unexpected USB driver"
        );
    }
    let mode = fs::read(node.join("dr_mode"))?;
    if role == "host" {
        // Only after the ep0 status stage and gadget teardown. Never detach a
        // live gadget or change a controller already owned by another driver.
        ensure!(
            bound && mode == b"otg\0" && !overlay.try_exists()?,
            "unexpected USB state"
        );
        ensure!(
            fs::read_to_string(udc.join("function"))?.trim().is_empty(),
            "a USB gadget is still bound"
        );
        ensure!(
            fs::read_to_string(udc.join("state"))?.trim() == "not attached",
            "gadget did not disconnect"
        );
        fs::create_dir(overlay).context("reserve private host overlay")?;
        fs::write(driver.join("unbind"), UDC_NAME).context("unbind gadget controller")?;
        fs::write(overlay.join("dtbo"), DTBO).context("load host overlay")?;
        ensure!(
            fs::read_to_string(overlay.join("status"))?.trim() == "applied"
                && fs::read(node.join("dr_mode"))? == b"host\0",
            "host overlay did not apply"
        );
        fs::write(driver.join("bind"), UDC_NAME).context("probe DWC2 host")?;
        fs::write(ROLE, "host")?;
        ensure!(
            !udc.try_exists()? && fs::read_to_string(ROLE)?.trim() == "host",
            "DWC2 did not enter host-only mode"
        );
        // A root hub can appear before its port. Keep just this new hub awake
        // through enumeration. Its entire lifetime ends on rebind to device.
        let until = Instant::now() + Duration::from_millis(1200);
        let (root, port) = loop {
            match root_hub(device) {
                Ok(pair) => break pair,
                Err(err) if Instant::now() >= until => return Err(err),
                Err(_) => std::thread::sleep(Duration::from_millis(10)),
            }
        };
        // The kernel/udev can re-enable autosuspend just after probe.
        // Confirm both policy and actual power state after the initial events.
        let pm = root.join("power");
        let mut active = false;
        for _ in 0..4 {
            fs::write(pm.join("control"), "on")?;
            std::thread::sleep(Duration::from_millis(30));
            if fs::read_to_string(pm.join("control"))?.trim() == "on"
                && fs::read_to_string(pm.join("runtime_status"))?.trim() == "active"
            {
                active = true;
                break;
            }
        }
        let enabled = fs::read_to_string(port.join("disable"))?;
        ensure!(enabled.trim() == "0", "DWC2 root port stayed disabled");
        crate::pibox::event(
            "usb",
            "usb_host",
            json!({
                "role":2, "ready":1, "active":active as u8, "ms":start.elapsed().as_millis(),
                "speed":fs::read_to_string(root.join("speed"))?.trim().parse::<u32>().unwrap_or(0)
            }),
        );
    } else {
        // Idempotent after success, a partial probe, or a process killed
        // between any two steps. ExecStopPost uses precisely this same path.
        if overlay.try_exists()? {
            if bound && mode == b"host\0" {
                fs::write(driver.join("unbind"), UDC_NAME).context("unbind DWC2 host")?;
            }
            fs::remove_dir(overlay).context("remove private host overlay")?;
        }
        ensure!(
            fs::read(node.join("dr_mode"))? == b"otg\0",
            "unexpected base USB mode"
        );
        if !device.join("driver").try_exists()? {
            fs::write(driver.join("bind"), UDC_NAME).context("restore DWC2 peripheral")?;
        }
        fs::write(ROLE, "device")?;
        ensure!(
            udc.join("state").try_exists()? && fs::read_to_string(ROLE)?.trim() == "device",
            "DWC2 peripheral is unavailable"
        );
        crate::pibox::event(
            "usb",
            "usb_device",
            json!({"role":1,"ms":start.elapsed().as_millis()}),
        );
    }
    Ok(())
}

impl RoleSwitch {
    pub fn revert_to_device(&self) {
        if let Err(e) = set_role("device") {
            crate::pibox::event("usb", "failure", json!({"stage":10,"role":1}));
            tracing::error!("could not restore DWC2 device mode: {e:#}");
        }
    }
}

pub fn switch_to_host() -> Result<RoleSwitch> {
    if let Err(err) = set_role("host") {
        let errno = err
            .downcast_ref::<std::io::Error>()
            .and_then(|e| e.raw_os_error())
            .unwrap_or(0);
        crate::pibox::event("usb", "failure", json!({"stage":9,"role":2,"errno":errno}));
        RoleSwitch.revert_to_device();
        return Err(err);
    }
    Ok(RoleSwitch)
}

pub fn log_role_snapshot(_label: &str) {
    let role = match fs::read_to_string(ROLE).unwrap_or_default().trim() {
        "host" => 2,
        "device" => 1,
        _ => 0,
    };
    let mut ready = false;
    let mut attached = false;
    if let Ok((_, port)) = root_hub(Path::new(DEVICE)) {
        ready = role == 2 && !Path::new(UDC).exists();
        if let Ok(state) = fs::read_to_string(port.join("state")) {
            attached = state.trim() != "not attached";
        }
    }
    crate::pibox::event(
        "usb",
        "usb_port",
        json!({"role":role,"ready":ready as u8,"connected":attached as u8}),
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pi_only_accepts_a_hub_with_its_own_bound_port() {
        let tree = tempfile::tempdir().unwrap();
        let c = tree.path().join(UDC_NAME);
        fs::create_dir_all(c.join("usb_role")).unwrap();
        fs::create_dir_all(tree.path().join("other/usb1/1-0:1.0/driver")).unwrap();
        let hub = c.join("usb3/3-0:1.0");
        fs::create_dir_all(hub.join("usb3-port1")).unwrap();
        assert!(root_hub(&c).is_err());
        fs::write(hub.join("usb3-port1/disable"), "0\n").unwrap();
        assert!(root_hub(&c).is_err());
        fs::create_dir(hub.join("driver")).unwrap();
        let (r, p) = root_hub(&c).unwrap();
        assert_eq!(r, c.join("usb3"));
        assert_eq!(p, hub.join("usb3-port1"));
    }

    #[test]
    fn pi_overlay_is_only_for_the_dwc2_node() {
        assert_eq!(&DTBO[..4], &[0xd0, 0x0d, 0xfe, 0xed]);
        for text in ["/axi/usb@480000\0", "dr_mode\0", "host\0"] {
            assert!(DTBO.windows(text.len()).any(|s| s == text.as_bytes()));
        }
    }
}
