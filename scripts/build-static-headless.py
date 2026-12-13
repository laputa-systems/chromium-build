#!/usr/bin/env python3
"""Build one non-official static headless Chromium slice offline."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import linux_runtime
from script_support import (
    EDGE_STATUS,
    ScriptFailure,
    atomic_json,
    fail_main,
    link_trace,
    require_file,
    require_network,
    run,
)

PATCHES = (
    "headless-static-musl.patch",
    "headless-static-mojo-cmsg-warning.patch",
    "headless-static-expat.patch",
    "headless-static-dawn-drm.patch",
    "headless-static-libc-interceptor.patch",
    "headless-static-crashpad-cdefs.patch",
    "headless-static-vulkan.patch",
    "headless-static-crashpad.patch",
)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare_source(root: Path, work: Path, metadata: Path, source: Path) -> None:
    patches = root / "config/patches"
    required_patches = (
        "headless-static-webrtc-ecn-warning.patch",
        "musl-base-linker-wrap-close.patch",
        "musl-mojo-cmsg-sign-compare.patch",
    )
    seed_report = require_file(metadata / "patches.json", "prepare the Chromium Wayland source first")
    seed = json.loads(seed_report.read_text(encoding="utf-8"))
    applied_patches = {item["name"]: item["sha256"] for item in seed["local_patches"]}
    for name in required_patches:
        if applied_patches.get(name) != digest(patches / name):
            raise ScriptFailure(f"the prepared source needs the current {name}; run update-integration")
    expected = {
        "seed_patches_sha256": digest(seed_report),
        "patches": {name: digest(patches / name) for name in PATCHES},
    }
    receipt = source / ".static-headless-source.json"
    if source.exists():
        if not receipt.is_file() or json.loads(receipt.read_text(encoding="utf-8")) != expected:
            raise ScriptFailure(f"static headless source inputs changed for {source}; preserve this work volume")
        return

    source.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="source-", dir=source.parent) as directory:
        pending = Path(directory) / "src"
        shutil.copytree(work / "src", pending, symlinks=True)
        for name in PATCHES:
            path = patches / name
            run(["/opt/laputa/bin/git", "-C", str(pending), "apply", str(path)])
        atomic_json(pending / receipt.name, expected)
        pending.replace(source)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slice", choices=("s2", "s3"))
    args = parser.parse_args()
    require_network("none", "static headless build")
    if os.environ["CHROMIUM_ARCH"] != "amd64":
        raise ScriptFailure("static headless Chromium builds require amd64")
    jobs = os.environ.get("JOBS", "1")
    if not jobs.isdecimal() or int(jobs) <= 0:
        raise ScriptFailure("JOBS must be a positive integer")

    root = Path(os.environ.get("CHROMIUM_BUILD_ROOT", "/opt/chromium-build"))
    work = Path(os.environ.get("CHROMIUM_WORK_ROOT", "/work"))
    metadata = Path(os.environ.get("CHROMIUM_METADATA_ROOT", work / "metadata"))
    source = work / "headless-static/src"
    out = work / "out/headless-static"
    evidence = metadata / "headless-static" / args.slice
    evidence.mkdir(parents=True, exist_ok=True)
    lock = json.loads((root / "config/inputs.lock").read_text(encoding="utf-8"))
    toolchain = lock["toolchain"]["architectures"]["amd64"]
    env = dict(os.environ, NINJA_STATUS=EDGE_STATUS)

    for relative in (
        "include/expat/expat.h",
        "include/expat/expat_external.h",
        "lib/libexpat.a",
        "lib/libz.a",
        "lib/libresolv.a",
    ):
        require_file(Path("/opt/static-musl/usr") / relative, "rebuild the static-headless builder image")
    prepare_source(root, work, metadata, source)
    profile = (root / "config/profiles/headless-static.gn").read_text(encoding="utf-8")
    profile = profile.replace("@TARGET_CPU@", "x64").replace("@CLANG_MAJOR@", lock["toolchain"]["version"].split(".")[0])
    if args.slice == "s3":
        for name in ("enable_swiftshader", "angle_enable_vulkan", "angle_enable_swiftshader"):
            profile = profile.replace(f"{name} = false\n", f"{name} = true\n")
        profile += 'angle_shared_libvulkan = false\nangle_vulkan_loader_dir = "//third_party/static_vulkan"\n'

    gn = str(source / "buildtools/linux64/gn")
    run([gn, "gen", str(out), f"--root={source}", "--fail-on-unused-args", f"--args={profile}"])
    profile_sha256 = hashlib.sha256(profile.encode()).hexdigest()
    executable = out / "headless_shell"
    trace = evidence / "headless_shell.link"
    receipt = evidence / "provenance.json"
    cache = ["/opt/kache/kache", "stats", "--json"]
    attempt = Path(tempfile.mkdtemp(prefix="attempt-", dir=evidence))
    (attempt / "kache-before.json").write_text(run(cache, capture_output=True).stdout, encoding="utf-8")
    log = attempt / "ninja.log"
    print(f"static headless {args.slice}: Ninja output in {log}", flush=True)
    started = time.monotonic()
    with log.open("w", encoding="utf-8") as stream:
        status = subprocess.run(
            ["ninja", "-C", str(out), "-j", jobs, "-d", "keeprsp", executable.name],
            env=env, stdout=stream, stderr=subprocess.STDOUT, check=False,
        ).returncode
    duration = time.monotonic() - started
    (attempt / "kache-after.json").write_text(run(cache, capture_output=True).stdout, encoding="utf-8")
    if status:
        raise ScriptFailure(f"Ninja exited {status}; output and resumable state remain in {log}")
    elf = linux_runtime.inspect_elf(executable, out)
    if elf.interpreter is not None or elf.needed:
        raise ScriptFailure(f"{executable.name} is dynamically linked")
    executable_sha256 = digest(executable)
    build_output = log.read_text(encoding="utf-8")
    if f"{EDGE_STATUS}LINK ./{executable.name}" in build_output:
        trace.write_text(link_trace(build_output, executable.name), encoding="utf-8")
        shutil.copy2(out / "headless_shell.rsp", evidence / "headless_shell.rsp")
    else:
        old = json.loads(require_file(receipt).read_text(encoding="utf-8"))
        if (old["executable_sha256"], old["profile_sha256"], old["trace_sha256"]) != (
            executable_sha256, profile_sha256, digest(trace),
        ):
            raise ScriptFailure("the retained linker trace does not match the current binary and profile")
    atomic_json(receipt, {
        "schema": 1,
        "slice": args.slice,
        "producer_revision": os.environ["CHROMIUM_SOURCE_REVISION"],
        "musl_image": os.environ["STATIC_MUSL_IMAGE"],
        "clang_sha256": toolchain["archive_sha256"],
        "source_receipt_sha256": digest(source / ".static-headless-source.json"),
        "profile_sha256": profile_sha256,
        "executable_sha256": executable_sha256,
        "trace_sha256": digest(trace),
        "duration_seconds": duration,
    })
    print(f"static headless {args.slice}: {executable_sha256} in {duration:.1f}s")


if __name__ == "__main__":
    raise SystemExit(fail_main("static headless build", main))
