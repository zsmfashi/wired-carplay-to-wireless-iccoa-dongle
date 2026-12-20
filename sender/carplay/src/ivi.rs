// SPDX-License-Identifier: GPL-3.0-only
// Pi CarLink contributors, adapted for Pi 5 on 2026-12-20.
//! Display coordinates and the second (wired iAP2) media-key input path.
//! Diagnostics record the kind of reports, never locations or device IDs.
use crate::airplay::hid;
use crate::iap2::control::ControlMessage;
use crate::pibox;
use serde_json::json;
use std::collections::HashMap;
use std::time::Instant;

/// Restrict pixel coordinates to one explicitly chosen viewport. All other
/// displays use the HID descriptor. This option never changes the output mode.
fn pixel_viewport(profile: &str) -> Option<(u32, u32)> {
    if profile == "peugeot-ivi" {
        return Some((1920, 640));
    }
    let (w, h) = profile.strip_prefix("pixels-")?.split_once('x')?;
    let size = (w.parse().ok()?, h.parse().ok()?);
    ((640..=1920).contains(&size.0)
        && (360..=1080).contains(&size.1)
        && size.0 % 2 == 0
        && size.1 % 2 == 0)
        .then_some(size)
}

#[derive(Default)]
pub struct TouchSpace {
    mode: u8,
    pressed: bool,
    last: (u16, u16),
}

impl TouchSpace {
    // A 5-byte absolute report can carry display pixels or logical units. Some
    // IVIs omit the UUID or report a generic 15-bit range but send pixels.
    // Keep the choice for the gesture and latch wider coordinates per session.
    pub fn position(
        &mut self,
        size: (u32, u32),
        contact: bool,
        raw: &[u8],
        decoded: (u16, u16),
        device: Option<&hid::HidDevice>,
    ) -> (u16, u16) {
        if !contact {
            self.pressed = false;
            return self.last;
        }
        let data = if raw.len() == 6 && device.is_some_and(|d| d.layout.uses_report_ids) {
            &raw[1..]
        } else {
            raw
        };
        let point = match data {
            [_, x0, x1, y0, y1] => Some((
                u16::from_le_bytes([*x0, *x1]) as u32,
                u16::from_le_bytes([*y0, *y1]) as u32,
            )),
            _ => None,
        };
        if !self.pressed {
            let previous = self.mode;
            let profile = std::env::var("PI_BOX_PROFILE").unwrap_or_else(|_| "peugeot-ivi".into());
            self.mode = match point {
                Some((x, y))
                    if pixel_viewport(&profile) == Some(size)
                        && x <= size.0
                        && y <= size.1
                        && previous <= 1 =>
                {
                    1
                }
                Some((x, y)) if device.is_none() && (previous == 3 || x > 32767 || y > 32767) => 3,
                _ => 2,
            };
            if self.mode != previous {
                pibox::event(
                    "car",
                    "input_report",
                    json!({
                        "type":self.mode,"bytes":raw.len(),"ready":device.is_some() as u8,"channel":0
                    }),
                );
            }
        }
        self.pressed = true;
        // Centre the normalized value within the exact pixel bin used by the
        // receiving process. Every display pixel survives the round trip.
        self.last = match (self.mode, point) {
            (1, Some((x, y))) => (
                ((x * 32768 + 16384) / size.0).min(32767) as u16,
                ((y * 32768 + 16384) / size.1).min(32767) as u16,
            ),
            (3, Some((x, y))) => ((x >> 1) as u16, (y >> 1) as u16),
            _ => (decoded.0.min(32767), decoded.1.min(32767)),
        };
        self.last
    }
}

#[derive(Default)]
pub struct WiredKeys {
    // Component IDs distinguish consumer controls from other accessories.
    devices: HashMap<u16, (Option<hid::HidLayout>, hid::KeyTracker)>,
}

impl WiredKeys {
    pub fn receive(&mut self, msg: &ControlMessage) -> Option<Vec<hid::KeyEdge>> {
        let component = match msg.param(0).map(|p| p.as_ref()) {
            Some([hi, lo]) => u16::from_be_bytes([*hi, *lo]),
            Some([id]) => *id as u16,
            _ => 0,
        };
        if msg.msg_id == 0x6803 {
            self.devices.remove(&component);
            return None;
        }
        if !self.devices.contains_key(&component) && self.devices.len() >= 16 {
            return None;
        }
        if msg.msg_id == 0x6800 {
            let layout = msg
                .params
                .iter()
                .filter(|(id, data)| *id != 0 && (9..=4096).contains(&data.len()))
                .map(|(_, data)| hid::parse_descriptor(data))
                .find(|layout| layout.application.is_some() && !layout.fields.is_empty());
            let consumer = layout
                .as_ref()
                .and_then(|l| l.application)
                .is_some_and(|u| hid::usage_page(u) == hid::PAGE_CONSUMER);
            pibox::event(
                "usb",
                "input_layout",
                json!({
                    "channel":1,"type":if consumer {2} else {3},"ready":layout.is_some() as u8
                }),
            );
            self.devices
                .insert(component, (layout, hid::KeyTracker::default()));
            return None;
        }
        if msg.msg_id != 0x6802 {
            return None;
        }
        // The component identifier in parameter 0 is not a key press.
        let report = msg.param(1)?.as_ref();
        let (layout, keys) = self.devices.entry(component).or_default();
        let pressed = match layout {
            Some(l) if l.application.map(hid::usage_page) == Some(hid::PAGE_CONSUMER) => {
                hid::pressed_usages(l, report)?
            }
            Some(_) => return None,
            None => match report {
                [0] => Vec::new(),
                [code @ (0xb0 | 0xb1 | 0xb5 | 0xb6 | 0xb7 | 0xcd)] => {
                    vec![hid::usage(hid::PAGE_CONSUMER, *code as u16)]
                }
                _ => return None,
            },
        };
        Some(keys.update("media", &pressed, Instant::now()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pixels_are_enabled_only_for_the_selected_viewport() {
        assert_eq!(pixel_viewport("peugeot-ivi"), Some((1920, 640)));
        assert_eq!(pixel_viewport("pixels-1280x480"), Some((1280, 480)));
        for name in [
            "generic",
            "pixels-801x480",
            "pixels-0x0",
            "1920x640",
            "pixels-1920x1200",
        ] {
            assert_eq!(pixel_viewport(name), None);
        }
    }

    #[test]
    fn peugeot_all_pixels_round_trip_including_corners_and_up() {
        let mut touch = TouchSpace::default();
        for i in 0..1920u32 {
            let j = i % 640;
            let raw = [1, i as u8, (i >> 8) as u8, j as u8, (j >> 8) as u8];
            let (x, y) = touch.position((1920, 640), true, &raw, (i as u16, j as u16), None);
            assert_eq!((x as u32 * 1920 / 32768, y as u32 * 640 / 32768), (i, j));
            assert_eq!(
                touch.position((1920, 640), false, &[0; 5], (0, 0), None),
                (x, y)
            );
        }
    }

    #[test]
    fn logical_range_is_preserved_on_the_next_top_left_gesture() {
        let mut touch = TouchSpace::default();
        let mid = touch.position((1920, 640), true, &[1, 0, 64, 0, 64], (16384, 16384), None);
        assert_eq!(mid, (16384, 16384));
        touch.position((1920, 640), false, &[0; 5], (0, 0), None);
        assert_eq!(
            touch.position((1920, 640), true, &[1, 1, 0, 2, 0], (1, 2), None),
            (1, 2)
        );
        let mut wide = TouchSpace::default();
        assert_eq!(
            wide.position(
                (1920, 640),
                true,
                &[1, 255, 255, 0, 128],
                (65535, 32768),
                None
            ),
            (32767, 16384)
        );
    }

    #[test]
    fn wired_keys_follow_param_one_and_ignore_telephony_and_repeats() {
        let mut keys = WiredKeys::default();
        let msg = |id, component: u8, value: &[u8]| ControlMessage {
            msg_id: id,
            params: vec![(0, vec![0, component].into()), (1, value.to_vec().into())],
        };
        let mut desc =
            hex::decode("050c0901a101150025017501950209b509b68102750695018103c0").unwrap();
        keys.receive(&msg(0x6800, 3, &desc));
        desc[1] = 0x0b;
        keys.receive(&msg(0x6800, 4, &desc));
        let next = hid::usage(hid::PAGE_CONSUMER, 0xb5);
        assert_eq!(
            keys.receive(&msg(0x6802, 3, &[1])),
            Some(vec![hid::KeyEdge::Down(next)])
        );
        assert!(keys.receive(&msg(0x6802, 3, &[1])).unwrap().is_empty());
        assert!(keys.receive(&msg(0x6802, 4, &[1])).is_none());
        assert!(matches!(
            keys.receive(&msg(0x6802, 3, &[0])).as_deref(),
            Some([hid::KeyEdge::Up(_, _)])
        ));
        keys.receive(&msg(0x6803, 3, &[]));
        assert!(keys.receive(&msg(0x6802, 3, &[1])).is_none());
        assert_eq!(
            keys.receive(&msg(0x6802, 3, &[0xb5])),
            Some(vec![hid::KeyEdge::Down(next)])
        );
        assert!(keys.receive(&msg(0x6802, 3, &[3, 0])).is_none());
    }
}
