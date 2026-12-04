#!/usr/bin/env python3
"""Move builder package locks to the revisions Alpine serves now.

Alpine keeps only the newest revision of a package, so a lock's exact
archives disappear from dl-cdn when a package is rebuilt. This resolves each
lock's world in a disposable container from the same base digest that
`chromium-build image` uses, then rewrites the lock's `world`, `resolved`,
`manifest_sha256` and `archives` from that install. Archives the lock already
holds are kept; every new one is downloaded from the CDN and hashed. Run
`python3 scripts/sources_lock.py write --fetch` afterwards.

Usage: scripts/relock_apks.py [--capture FILE | --save-capture FILE] LOCK...
Example: python3 scripts/relock_apks.py config/packages.amd64.lock

Ctrl-C stops after the current download; a lock is replaced only once its
rewrite is complete, so rerunning is safe.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APK_ARCH = {"amd64": "x86_64", "arm64": "aarch64"}
ENTRY = re.compile(r"(?P<name>.+)-(?P<version>[0-9][^-]*-r[0-9]+)")
BASE_IMAGE = re.compile(r"platform=linux/(?P<arch>amd64|arm64)\n\s+base_image=(?P<image>\S+)")
RESOLVE = """set -eu
printf '%s\\n' $REPOSITORIES > /etc/apk/repositories
apk update -q
echo '#base'
apk info -v | sort
apk add -q --no-cache $WORLD
echo '#installed'
apk info -v | sort
"""


def split_entry(entry):
    match = ENTRY.fullmatch(entry)
    if match is None:
        raise ValueError(f"not an apk name-version entry: {entry!r}")
    return match["name"], match["version"]


def parse_capture(output):
    sections = {"#base": [], "#installed": []}
    current = None
    for line in output.splitlines():
        line = line.strip()
        if line in sections:
            current = sections[line]
        elif line and current is not None:
            current.append(line)
    if not sections["#base"] or not sections["#installed"]:
        raise ValueError("container output lacks the base or installed package list")
    return {"base": sections["#base"], "installed": sections["#installed"]}


def builder_base_images(script_text):
    images = {match["arch"]: match["image"] for match in BASE_IMAGE.finditer(script_text)}
    if set(images) != set(APK_ARCH):
        raise ValueError("chromium-build does not name one base image per architecture")
    return images


def relock(lock, capture, describe):
    """Return `lock` rewritten to the capture's installed set.

    `describe(entry)` returns the archive record for a package that is new
    to the lock's archives.
    """
    installed = sorted(capture["installed"])
    base = set(capture["base"])
    versions = dict(split_entry(entry) for entry in installed)
    world = []
    for pinned in lock["world"]:
        name = pinned.split("=", 1)[0]
        if name not in versions:
            raise ValueError(f"{name}: not installed from the lock's world")
        world.append(f"{name}={versions[name]}")
    archives = {}
    for entry in installed:
        if entry not in base:
            archives[entry] = lock["archives"].get(entry) or describe(entry)
    manifest = hashlib.sha256(("\n".join(installed) + "\n").encode()).hexdigest()
    return {**lock, "world": world, "resolved": installed, "manifest_sha256": manifest, "archives": archives}


def capture_lock(lock, base_image):
    arch = lock["architecture"]
    command = [
        "docker", "run", "--rm", "--platform", f"linux/{arch}",
        "-e", f"REPOSITORIES={' '.join(lock['repositories'])}",
        "-e", f"WORLD={' '.join(pinned.split('=', 1)[0] for pinned in lock['world'])}",
        base_image, "sh", "-c", RESOLVE,
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=900)
    if result.returncode != 0:
        raise SystemExit(f"{lock['architecture']} resolve failed:\n{result.stderr}{result.stdout}")
    return parse_capture(result.stdout)


def write_atomic(path, text):
    temporary = path.with_name(f".{path.name}.part")
    try:
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def fetch(url):
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def describer(lock):
    arch = APK_ARCH[lock["architecture"]]

    def describe(entry):
        _, version = split_entry(entry)
        for repository in lock["repositories"]:
            url = f"{repository}/{arch}/{entry}.apk"
            body = fetch(url)
            if body is not None:
                return {
                    "url": url,
                    "sha512": hashlib.sha512(body).hexdigest(),
                    "sha256": hashlib.sha256(body).hexdigest(),
                    "size": len(body),
                    "version": version,
                }
        raise SystemExit(f"{entry}: no repository serves {arch}/{entry}.apk")

    return describe


def with_describe_cache(describe):
    """Share one download between locks that need the same archive."""
    seen = {}

    def cached(entry):
        return seen.setdefault(entry, describe(entry))

    return cached


def prefetch(lock, capture, describe):
    pending = [entry for entry in capture["installed"]
               if entry not in set(capture["base"]) and entry not in lock["archives"]]
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(describe, pending))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("locks", nargs="+", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--capture", type=Path, help="read container output saved by --save-capture")
    mode.add_argument("--save-capture", type=Path, help="only run the container and write its output here as JSON")
    args = parser.parse_args()

    images = builder_base_images((ROOT / "chromium-build").read_text(encoding="utf-8"))
    saved = json.loads(args.capture.read_text(encoding="utf-8")) if args.capture else {}
    locks = {path: json.loads(path.read_text(encoding="utf-8")) for path in args.locks}
    if args.save_capture:
        captures = {str(path): capture_lock(lock, images[lock["architecture"]]) for path, lock in locks.items()}
        write_atomic(args.save_capture, json.dumps(captures, indent=2) + "\n")
        return
    for path, lock in locks.items():
        capture = saved[str(path)] if args.capture else capture_lock(lock, images[lock["architecture"]])
        describe = with_describe_cache(describer(lock))
        prefetch(lock, capture, describe)
        updated = relock(lock, capture, describe)
        write_atomic(path, json.dumps(updated, indent=2) + "\n")
        changed = sorted(set(updated["resolved"]) ^ set(lock["resolved"]))
        print(f"{path}: {len(changed)} entries changed", file=sys.stderr)


if __name__ == "__main__":
    main()
