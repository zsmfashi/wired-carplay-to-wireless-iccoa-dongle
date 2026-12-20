#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Review a local source tree or git archive ZIP. Prints file locations, never matched secrets."""

import argparse
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import subprocess
from urllib.parse import unquote, urlsplit
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXTENSIONS = {
    ".dts",
    ".example",
    ".json",
    ".lock",
    ".md",
    ".nft",
    ".patch",
    ".py",
    ".rs",
    ".service",
    ".sh",
    ".target",
    ".toml",
    ".txt",
    ".yml",
    ".yaml",
}
REQUIRED = {
    "README.md",
    "AGENTS.md",
    "agent.md",
    "CONTRIBUTING.md",
    "contribute.md",
    "LICENSE",
    "THIRD_PARTY.md",
    "LICENSES/0BSD.txt",
    "LICENSES/LGPL-3.0-only.txt",
    "SECURITY.md",
    "sender/orangecar.json",
    "sender/Cargo.lock",
    "units/picarlink.target",
}
DENIED = {
    ".git",
    ".ssh",
    ".venv",
    "__pycache__",
    "reports",
    "firmware",
    "backups",
    "diagnostics",
    "target",
    "build",
    "dist",
    "open_carlink_pc",
    "private",
    "identity.json",
    "peers.json",
    "passphrase",
    "pairing-code",
    "known_hosts",
    "id_ed25519",
    "id_rsa",
    "settings",
}
SIGNALS = {
    "home directory": re.compile(r"(?i)(?:[A-Z]:[\\/](?:Users|Projects)[\\/]|/(?:home|Users)/[^\s/]+/)"),
    "credential block": re.compile(r"-----BEGIN [A-Z0-9 ]*(?:PRIVATE KEY|CERTIFICATE)-----"),
    "SSH public key": re.compile(r"ssh-(?:ed25519|rsa)\s+[A-Za-z0-9+/]{30,}"),
    "access token": re.compile(r"\b(?:gh[pousr]_|github_pat_|sk-proj-)[A-Za-z0-9_-]{12,}"),
    "mail address": re.compile(r"(?i)\b[\w.+-]+@(?!example\.invalid\b)[\w.-]+\.[a-z]{2,}\b"),
    "device address": re.compile(r"(?i)\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b"),
    "network address": re.compile(r"(?<![.\w])(?:\d{1,3}\.){3}\d{1,3}(?![.\w])"),
}
# Loopback, synthetic fixtures, the two projection subnets, DHCP range and mask.
ALLOWED_NET = {
    "127.0.0.1",
    "127.0.0.2",
    "192.168.0.0",
    "192.168.0.1",
    "192.168.0.2",
    "192.168.77.0",
    "192.168.77.1",
    "192.168.77.20",
    "192.168.77.39",
    "255.255.255.0",
}


def review(files):
    issues = []
    for required in sorted(REQUIRED - files.keys()):
        issues.append(f"{required} missing")
    folded = set()
    directories = {str(p) for name in files for p in PurePosixPath(name).parents}
    for name, data in files.items():
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in name
            or name.casefold() in folded
            or any(part.casefold() in DENIED for part in path.parts)
        ):
            issues.append(f"{name} forbidden or ambiguous path")
        folded.add(name.casefold())
        if name not in ("LICENSE", ".gitignore", ".gitattributes") and path.suffix not in EXTENSIONS:
            issues.append(f"{name} unexpected file type")
        if len(data) > 2_000_000 or b"\0" in data:
            issues.append(f"{name} binary or oversized")
            continue
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            issues.append(f"{name} not UTF-8")
            continue
        for number, line in enumerate(content.splitlines(), 1):
            for label, pattern in SIGNALS.items():
                for match in pattern.finditer(line):
                    token = match[0]
                    if label == "network address" and token in ALLOWED_NET:
                        continue
                    if label == "device address" and (
                        (
                            name.startswith("tests/")
                            and token in (bytes(6).hex(":"), bytes.fromhex("020000000001").hex(":"))
                        )
                        or (
                            name == "sender/patches/main.rs.patch"
                            and line.startswith("-")
                            and token == bytes.fromhex("d0817ac0ffee").hex(":")
                        )
                    ):
                        continue
                    if (
                        label == "home directory"
                        and token == "/home/" + "builder/"
                        and name.startswith(".github/")
                    ):
                        continue
                    issues.append(f"{name}:{number} review {label}")
            if path.suffix == ".md":
                for link in re.findall(r"\]\(([^ )\n]+)\)", line):
                    target = urlsplit(link)
                    if target.scheme in ("https", "http") or not target.path:
                        continue
                    dest = posixpath.normpath(posixpath.join(str(path.parent), unquote(target.path)))
                    if dest not in files and dest not in directories:
                        issues.append(f"{name}:{number} unresolved local link")
    return issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Source ZIP from git archive, with optional prefix")
    args = parser.parse_args()
    files = {}
    if args.archive:
        with zipfile.ZipFile(args.archive) as archive:
            entries = [e for e in archive.infolist() if not e.is_dir()]
            if not entries or sum(e.file_size for e in entries) > 16_000_000:
                raise SystemExit("Unexpected archive size")
            prefix = entries[0].filename.partition("/")[0] + "/"
            if not all(e.filename.startswith(prefix) for e in entries):
                prefix = ""
            for item in entries:
                name = item.filename.removeprefix(prefix)
                if name in files or stat.S_ISLNK(item.external_attr >> 16) or prefix in ("../", "/"):
                    raise SystemExit("Unexpected archive member")
                files[name] = archive.read(item)
    else:
        if (ROOT / ".git").exists():
            names = (
                subprocess.check_output(
                    ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
                )
                .decode("utf-8")
                .split("\0")
            )
            items = [ROOT / name for name in names if name]
        else:
            items = [
                p
                for p in ROOT.rglob("*")
                if p.is_file()
                and not set(p.relative_to(ROOT).parts) & {"build", ".venv", "__pycache__", ".ruff_cache"}
            ]
        for path in items:
            if path.is_symlink() or not path.is_file():
                raise SystemExit(f"Expected a regular file at {path.relative_to(ROOT)}")
            files[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    issues = review(files)
    if issues:
        raise SystemExit("\n".join(issues))
    print(
        f"Checked {len(files)} source files and relative links. Review the diff and author metadata as well."
    )


if __name__ == "__main__":
    main()
