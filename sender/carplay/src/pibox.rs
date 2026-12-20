// SPDX-License-Identifier: GPL-3.0-only
// Pi CarLink contributors, adapted for Pi 5 on 2026-12-20.
//! Linux IPC for the Raspberry Pi 5 ICCOA sink. No traffic is logged.
use serde_json::json;
use std::os::unix::net::UnixDatagram;
use std::path::PathBuf;
use std::sync::OnceLock;

/// One locally administered identifier for mDNS, iAP2 and the media session.
/// The installer supplies five random bytes per unit. Bench sessions are ephemeral.
pub fn device_id() -> &'static str {
    static ID: OnceLock<String> = OnceLock::new();
    ID.get_or_init(|| {
        let tail: [u8; 5] = std::env::var("PI_BOX_DEVICE_ID")
            .ok()
            .and_then(|s| hex::decode(s).ok())
            .and_then(|v| v.try_into().ok())
            .unwrap_or_else(rand::random);
        let [a, b, c, d, e] = tail;
        format!("02:{a:02x}:{b:02x}:{c:02x}:{d:02x}:{e:02x}")
    })
}

#[test]
fn one_local_identity_per_process() {
    let first = device_id();
    assert_eq!(first, device_id());
    assert!(first.starts_with("02:"));
    assert_eq!(first.len(), 17);
}

pub fn path(name: &str) -> PathBuf {
    PathBuf::from(std::env::var_os("PI_BOX_RUN").unwrap_or_else(|| "/run/picarlink".into())).join(name)
}

pub fn send(name: &str, data: &[u8]) -> bool {
    static TX: OnceLock<Option<UnixDatagram>> = OnceLock::new();
    TX.get_or_init(|| {
        let s = UnixDatagram::unbound().ok()?;
        s.set_nonblocking(true).ok()?;
        Some(s)
    })
    .as_ref()
    .is_some_and(|s| s.send_to(data, path(name)).is_ok())
}

pub fn event(source: &str, event: &str, stats: serde_json::Value) {
    let source = if std::env::var_os("PI_BOX_PREVIEW").is_some() {
        "bench"
    } else {
        source
    };
    send(
        "events",
        json!([source, event, stats]).to_string().as_bytes(),
    );
}

pub fn key(code: u16, channel: u8) {
    let [hi, lo] = code.to_be_bytes();
    let sent = send("input.sock", &[2, hi, lo]);
    event(
        "car",
        "key",
        json!({"code":code,"tx":sent as u8,"channel":channel}),
    );
}

pub fn touch(action: u8, x: u16, y: u16) {
    let [xh, xl] = x.to_be_bytes();
    let [yh, yl] = y.to_be_bytes();
    let sent = send("input.sock", &[1, action, xh, xl, yh, yl]);
    if action != 2 || !sent {
        event("car", "touch", json!({"action":action,"tx":sent as u8}));
    }
}

pub async fn screen_source(width: u32, height: u32) -> anyhow::Result<tokio::net::UnixStream> {
    use tokio::io::AsyncWriteExt;
    anyhow::ensure!(
        (320..=2560).contains(&width)
            && (200..=1440).contains(&height)
            && width % 2 == 0
            && height % 2 == 0,
        "unsupported display size"
    );
    for _ in 0..80 {
        if let Ok(mut stream) = tokio::net::UnixStream::connect(path("video.sock")).await {
            stream.write_all(&width.to_be_bytes()).await?;
            stream.write_all(&height.to_be_bytes()).await?;
            return Ok(stream);
        }
        tokio::time::sleep(std::time::Duration::from_millis(100)).await;
    }
    anyhow::bail!("screen producer unavailable")
}
