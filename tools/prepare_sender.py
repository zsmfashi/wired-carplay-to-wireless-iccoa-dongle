#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Stage a checked subset of OrangeCar plus the Pi 5 changes. Never run as root."""

import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
SENDER = ROOT / "sender"
LOCK = json.loads((SENDER / "orangecar.json").read_text("utf-8"))
REV = LOCK["commit"]
URL = f"https://codeload.github.com/sbuysse/orangecar/tar.gz/{REV}"
LIMIT = 32 * 1024 * 1024
BUILD = ROOT / "build"
OUTPUT = BUILD / "orangecar"


def snapshot(folder):
    return {
        item.relative_to(folder).as_posix(): hashlib.sha256(item.read_bytes()).hexdigest()
        for item in sorted(folder.rglob("*"))
        if item.is_file() and item != folder / ".prepared.json"
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--fetch", action="store_true", help="Download the pinned GitHub tarball")
    sources.add_argument("--source", type=Path, help="Local checkout or .tar.gz of the pinned commit")
    sources.add_argument(
        "--check", action="store_true", help="Offline check of the prepared tree and project inputs"
    )
    parser.add_argument(
        "--refresh", action="store_true", help="Replace a clean generated tree after editing sender/"
    )
    parser.add_argument(
        "--record",
        metavar="carplay/src/path.rs",
        help="Save a single edited upstream module as a patch after verifying its original",
    )
    args = parser.parse_args()
    if BUILD.is_symlink() or OUTPUT.is_symlink():
        parser.error("build paths must be real directories")
    state = OUTPUT / ".prepared.json"
    if args.record and (args.check or args.refresh):
        parser.error("Use --record with --source or --fetch only")
    if args.check:
        if not state.is_file():
            parser.error("First run tools/prepare_sender.py with --fetch or --source")
        saved = json.loads(state.read_text("utf-8"))
        if (
            snapshot(OUTPUT) != saved.get("outputs")
            or snapshot(SENDER) != saved.get("inputs")
            or any(p.is_symlink() for p in OUTPUT.rglob("*"))
        ):
            raise SystemExit(
                "Sender files have changed. Save local edits and re-run preparation with --refresh."
            )
        print("Sender tree and inputs verified.")
        return
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="stage-") as directory:
        work = Path(directory)
        tree = work / "source"
        tree.mkdir()
        source = args.source
        if args.fetch:
            source = work / "source.tar.gz"
            with urlopen(URL, timeout=60) as stream, source.open("wb") as out:
                for chunk in iter(lambda: stream.read(65536), b""):
                    if out.tell() + len(chunk) > LIMIT:
                        raise SystemExit("Unexpected archive size")
                    out.write(chunk)

        # Never extract arbitrary paths, symlinks, or archive permissions.
        wanted = LOCK["files"]
        inputs = {}
        if source.is_dir():
            for name in wanted:
                item = source / name
                if not item.resolve().is_relative_to(source.resolve()) or item.stat().st_size > LIMIT:
                    raise SystemExit(f"Unexpected source path or size for {name}")
                inputs[name] = item.read_bytes()
        else:
            with tarfile.open(source, "r|gz") as archive:
                for item in archive:
                    name = item.name.removeprefix(f"orangecar-{REV}/")
                    if name not in wanted:
                        continue
                    if name in inputs or not item.isfile() or item.size > LIMIT:
                        raise SystemExit(f"Unexpected archive entry for {name}")
                    inputs[name] = archive.extractfile(item).read()
        for name, expected in wanted.items():
            if name not in inputs:
                raise SystemExit(f"Missing upstream source {name} at {REV}")
            contents = inputs[name].replace(b"\r\n", b"\n")
            if hashlib.sha256(contents).hexdigest() != expected:
                raise SystemExit(f"Unexpected SHA-256 for {name} at {REV}")
            target = tree / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(contents)

        for name in ("Cargo.lock", "Cargo.toml"):
            shutil.copyfile(SENDER / name, tree / name)
        shutil.copytree(SENDER / "carplay", tree / "carplay", dirs_exist_ok=True)
        # Keep git apply inside the disposable directory even in a nested checkout.
        env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(work))
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            env.pop(key, None)
        apply = ["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "apply", "--no-index"]
        if args.record:
            name = args.record
            if name not in wanted or not name.startswith("carplay/src/") or not name.endswith(".rs"):
                parser.error(
                    "Only a pinned upstream Rust module can be recorded. Edit local files in sender/ directly."
                )
            saved = json.loads(state.read_text("utf-8"))
            before, now = saved["outputs"], snapshot(OUTPUT)
            changes = {n for n in set(before) | set(now) if before.get(n) != now.get(n)}
            if (
                changes != {name}
                or name not in now
                or saved["inputs"] != snapshot(SENDER)
                or any(p.is_symlink() for p in OUTPUT.rglob("*"))
            ):
                parser.error(
                    "Start with a verified tree. Edit just the named file, with no other pending changes."
                )
            original, edited = tree / name, OUTPUT / name
            new = edited.read_bytes()
            if b"\r" in new or not new.endswith(b"\n"):
                parser.error("Use UTF-8, LF, and a final newline")
            diff = "".join(
                difflib.unified_diff(
                    original.read_text("utf-8").splitlines(True),
                    new.decode("utf-8").splitlines(True),
                    fromfile="a/" + name,
                    tofile="b/" + name,
                    n=3,
                )
            )
            if not diff:
                parser.error("This would remove all changes. Review the patch in sender/ directly.")
            patch = SENDER / "patches" / (name.removeprefix("carplay/src/").replace("/", "-") + ".patch")
            pending = work / "new.patch"
            pending.write_bytes(diff.encode("utf-8"))
            subprocess.run([*apply, "--whitespace=error", str(pending)], cwd=tree, check=True, env=env)
            if original.read_bytes() != new:
                raise SystemExit("Patch round trip changed the file")
            pending.replace(patch)
            state.write_text(
                json.dumps({"inputs": snapshot(SENDER), "outputs": now}, indent=2) + "\n", encoding="utf-8"
            )
            print(f"Saved {patch.relative_to(ROOT)}. Review git diff before committing.")
            return
        for patch in sorted((SENDER / "patches").glob("*.patch")):
            subprocess.run(
                [*apply, "--whitespace=nowarn", str(patch)],
                cwd=tree,
                check=True,
                env=env,
            )
        current = {"inputs": snapshot(SENDER), "outputs": snapshot(tree)}
        (tree / ".prepared.json").write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
        if OUTPUT.exists():
            if not state.is_file() or any(p.is_symlink() for p in OUTPUT.rglob("*")):
                raise SystemExit("Unrecognized build/orangecar. Move it aside first.")
            old = json.loads(state.read_text("utf-8"))
            if snapshot(OUTPUT) != old.get("outputs", old):
                raise SystemExit(
                    "Generated tree contains local changes. Save those edits outside build/ first."
                )
            if current == old:
                print(f"Verified existing sender from {REV}")
                return
            if not args.refresh:
                raise SystemExit("Sources changed. Use --refresh after saving local work.")
            OUTPUT.rename(work / "previous")
        try:
            tree.rename(OUTPUT)
        except OSError:
            if (work / "previous").is_dir():
                (work / "previous").rename(OUTPUT)
            raise
    print(f"Checked {len(wanted)} upstream files from {REV}. Prepared build/orangecar.")


if __name__ == "__main__":
    main()
