# SPDX-License-Identifier: 0BSD
"""Private projection WLAN. No upstream forwarding, management, DNS or default route."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import time
from logbook import emit
from carlink.discovery import Identity
from viewport import wireless

run = Path("/run/picarlink")
store = Path("/var/lib/picarlink")
os.umask(0o077)
children = []
done = False
filtered = False
addressed = False


def stop(*args):
    global done
    done = True


signal.signal(signal.SIGTERM, stop)
stage = 50
try:
    country, channel = wireless()
    identity = store / "identity.json"
    if not identity.exists():
        data = Identity.create()
        path = identity.with_suffix(".tmp")
        path.write_text(json.dumps(asdict(data)))
        path.replace(identity)
    psk = secrets.token_hex(12)
    (run / "next-psk").write_text(psk)
    (run / "next-psk").replace(run / "passphrase")
    (run / "ap.conf").write_text(f"""interface=wlan0
driver=nl80211
ctrl_interface=/run/picarlink/hostapd
ssid=CarLink-Pi5
country_code={country}
ieee80211d=1
hw_mode=g
channel={channel}
ieee80211n=1
wmm_enabled=1
auth_algs=1
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
wpa_passphrase={psk}
ap_isolate=1
max_num_sta=1
logger_syslog=0
logger_stdout=0
""")
    stage = 51
    for _ in range(100):
        if Path("/sys/class/net/wlan0").exists():
            break
        time.sleep(0.1)
    stage = 52
    subprocess.run(["nft", "-f", "/usr/libexec/picarlink/wlan.nft"], check=True)
    filtered = True
    subprocess.run(["ip", "addr", "replace", "192.168.77.1/24", "dev", "wlan0"], check=True)
    addressed = True
    stage = 53
    children.append(subprocess.Popen(["hostapd", str(run / "ap.conf")]))
    for _ in range(100):
        if children[0].poll() is not None:
            raise RuntimeError("hostapd stopped")
        if (run / "hostapd/wlan0").exists():
            status = subprocess.run(
                ["hostapd_cli", "-p", str(run / "hostapd"), "-i", "wlan0", "status"],
                capture_output=True,
                timeout=3,
            )
            if b"state=ENABLED" in status.stdout:
                break
        time.sleep(0.1)
    else:
        raise RuntimeError("AP failed to become ready")
    stage = 54
    children.append(
        subprocess.Popen(
            [
                "dnsmasq",
                "--keep-in-foreground",
                "--conf-file=/dev/null",
                "--port=0",
                "--interface=wlan0",
                "--bind-interfaces",
                "--except-interface=lo",
                "--dhcp-range=192.168.77.20,192.168.77.39,255.255.255.0,10m",
                "--dhcp-option=3",
                "--dhcp-option=6",
                "--dhcp-authoritative",
                "--leasefile-ro",
                "--no-hosts",
                "--no-resolv",
                "--log-facility=-",
                "--quiet-dhcp",
                "--pid-file=/run/picarlink/ap-dhcp.pid",
            ]
        )
    )
    time.sleep(0.1)
    if children[-1].poll() is not None:
        raise RuntimeError("DHCP stopped")
    emit("radio", "ap_ready", channel=channel)
    import socket

    if "NOTIFY_SOCKET" in os.environ:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(b"READY=1", os.environ["NOTIFY_SOCKET"].replace("@", "\0", 1))
    last = 0
    while not done:
        if any(p.poll() is not None for p in children):
            raise RuntimeError("AP child stopped")
        status = subprocess.run(
            ["hostapd_cli", "-p", str(run / "hostapd"), "-i", "wlan0", "status"],
            capture_output=True,
            timeout=3,
        )
        if b"state=ENABLED" not in status.stdout:
            raise RuntimeError("Access point control unavailable")
        count = int(any(line in (b"num_sta[0]=1", b"num_sta=1") for line in status.stdout.splitlines()))
        if count != last:
            emit("radio", "wifi_client", clients=count)
            last = count
        time.sleep(2)
except Exception as exc:
    emit("radio", "failure", stage=stage, errno=getattr(exc, "errno", 0) or 0)
    raise
finally:
    for child in children:
        if child.poll() is None:
            child.terminate()
    for child in children:
        try:
            child.wait(1)
        except subprocess.TimeoutExpired:
            child.kill()
    (run / "passphrase").unlink(missing_ok=True)
    (run / "ap.conf").unlink(missing_ok=True)
    (run / "next-psk").unlink(missing_ok=True)
    if addressed:
        subprocess.run(["ip", "addr", "del", "192.168.77.1/24", "dev", "wlan0"], check=False)
    if filtered:
        subprocess.run(["nft", "delete", "table", "inet", "picarlink"], check=False)
