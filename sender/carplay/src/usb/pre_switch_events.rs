// SPDX-License-Identifier: GPL-3.0-only
// Pi CarLink contributors, adapted for Pi 5 on 2026-12-20.
//! Exercise the production FunctionFS event handler on a socket pair. No USB
//! controller, personal identity, actual phone or vehicle is used in these tests.
use super::*;
use std::io::{Read, Write};
use std::os::fd::OwnedFd;
use std::os::unix::net::UnixStream;
use std::time::Instant;

#[test]
fn peugeot_query_cancels_detect_and_only_carplay_switches() {
    for value in [0u8, 1] {
        let (device, mut car) = UnixStream::pair().unwrap();
        device
            .set_read_timeout(Some(Duration::from_secs(1)))
            .unwrap();
        car.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
        let ep = Ep0 {
            config: 2,
            file: File::from(OwnedFd::from(device)),
        };
        let mut count = 0;
        let mut probe = Probe::Idle;
        let first = [0x21, 9, 0x0e, 2, 2, 0, 10, 0, FUNCTIONFS_SETUP, 0, 0, 0];
        let body = [0x0e, 0, 0xff, 0x55, 2, 0, 0xee, 0x10, 0, 0];
        car.write_all(&first).unwrap();
        car.write_all(&body).unwrap();
        assert_eq!(handle_event(&ep, &mut count, &mut probe).unwrap(), None);
        if crate::usb::pre_switch::delay_ms() > 0 {
            assert!(matches!(probe, Probe::Waiting(_)));
        }
        // Keep this test meaningful even outside the deployed environment.
        probe.observe(&body, Instant::now(), 1500);
        assert!(matches!(probe, Probe::Waiting(_)));
        car.write_all(&[0xc0, 0x53, 0, 0, 0, 0, 4, 0, FUNCTIONFS_SETUP, 0, 0, 0])
            .unwrap();
        assert_eq!(handle_event(&ep, &mut count, &mut probe).unwrap(), None);
        let mut reply = [0; 4];
        car.read_exact(&mut reply).unwrap();
        assert_eq!(reply, [1, 0, 0, 0]);
        assert!(matches!(probe, Probe::Closed));
        // Retried detection after a capability read must stay quiet.
        car.write_all(&first).unwrap();
        car.write_all(&body).unwrap();
        assert_eq!(handle_event(&ep, &mut count, &mut probe).unwrap(), None);
        assert_eq!(
            probe.take_echo(Instant::now() + Duration::from_secs(3)),
            None
        );
        car.write_all(&[0x40, 0x51, value, 0, 0, 0, 0, 0, FUNCTIONFS_SETUP, 0, 0, 0])
            .unwrap();
        let result = handle_event(&ep, &mut count, &mut probe).unwrap();
        assert_eq!(
            result,
            (value == 1).then_some(CaptureOutcome::RoleSwitchRequested)
        );
        assert_eq!(count, 4);
    }
}

#[test]
fn no_detect_after_deselect_suspend_or_unbind() {
    for kind in [
        FUNCTIONFS_DISABLE,
        FUNCTIONFS_SUSPEND,
        FUNCTIONFS_UNBIND,
        FUNCTIONFS_ENABLE,
    ] {
        let (device, mut car) = UnixStream::pair().unwrap();
        let ep = Ep0 {
            config: 2,
            file: File::from(OwnedFd::from(device)),
        };
        let mut probe = Probe::Waiting(Instant::now());
        car.write_all(&[0, 0, 0, 0, 0, 0, 0, 0, kind, 0, 0, 0])
            .unwrap();
        assert_eq!(handle_event(&ep, &mut 0, &mut probe).unwrap(), None);
        assert_eq!(probe.take_echo(Instant::now()), None);
    }
}
