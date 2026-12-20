// SPDX-License-Identifier: GPL-3.0-only
// Pi CarLink contributors, adapted for Pi 5 on 2026-12-20.
//! The Peugeot IVI selects USB configuration 2 before it asks for CarPlay. Leave the
//! descriptors intact. Never start an accessory session on this fallback path.
use crate::iap2::link::IAP2_DETECT;
use std::time::{Duration, Instant};

pub fn delay_ms() -> u64 {
    if !super::hid_iap2::enabled()
        && !super::ffs::hide_carplay_capability()
        && std::env::var("PI_BOX_DETECT_FALLBACK").as_deref() == Ok("1")
    {
        1500
    } else {
        0
    }
}

#[derive(Default)]
pub(super) enum Probe {
    #[default]
    Idle,
    Waiting(Instant),
    Closed,
}

impl Probe {
    // Only a complete iAP2 Detect frame on the iPod HID endpoint qualifies.
    // No arbitrary payload, session data or other HID report is ever echoed.
    pub(super) fn observe(&mut self, report: &[u8], now: Instant, delay: u64) {
        if matches!(self, Self::Idle)
            && delay > 0
            && (8..=10).contains(&report.len())
            && report[..2] == [0x0e, 0]
            && report[2..8] == IAP2_DETECT
            && report[8..].iter().all(|&v| v == 0)
        {
            *self = Self::Waiting(now + Duration::from_millis(delay));
            crate::pibox::event("usb", "iap", serde_json::json!({"stage":64,"ms":delay}));
        }
    }

    pub(super) fn take_echo(&mut self, now: Instant) -> Option<Vec<u8>> {
        if matches!(self, Self::Waiting(deadline) if now >= *deadline) {
            *self = Self::Closed;
            return Some(IAP2_DETECT.to_vec());
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const DETECT: &[u8] = &[0x0e, 0, 0xff, 0x55, 2, 0, 0xee, 0x10, 0, 0];

    #[test]
    fn fallback_echoes_only_detect_once_without_extending_on_retries() {
        let mut probe = Probe::Idle;
        let start = Instant::now();
        probe.observe(DETECT, start, 1500);
        probe.observe(DETECT, start + Duration::from_secs(1), 1500);
        assert_eq!(probe.take_echo(start + Duration::from_millis(1499)), None);
        let echo = probe
            .take_echo(start + Duration::from_millis(1500))
            .unwrap();
        assert_eq!(echo, IAP2_DETECT);
        assert_eq!(
            super::super::hid_iap2::encode_frame(&echo),
            [vec![2, 0, 0xff, 0x55, 2, 0, 0xee, 0x10, 0, 0]]
        );
        probe.observe(DETECT, start + Duration::from_secs(2), 1500);
        assert_eq!(probe.take_echo(start + Duration::from_secs(5)), None);
    }

    #[test]
    fn no_generic_hid_or_session_payload_echo() {
        let mut probe = Probe::Idle;
        let now = Instant::now();
        probe.observe(DETECT, now, 0);
        for end in 0..8 {
            probe.observe(&DETECT[..end], now, 1500);
        }
        for i in 0..DETECT.len() {
            let mut changed = DETECT.to_vec();
            changed[i] ^= 1;
            probe.observe(&changed, now, 1500);
        }
        probe.observe(&[0x0e, 0, 0xff, 0x5a, 0, 9, 0x40, 1, 0, 0], now, 1500);
        assert!(matches!(probe, Probe::Idle));
        assert_eq!(probe.take_echo(now + Duration::from_secs(5)), None);
    }
}
