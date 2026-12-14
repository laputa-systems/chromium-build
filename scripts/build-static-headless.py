#!/usr/bin/env python3
"""Build one non-official static headless Chromium slice offline."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import linux_runtime
import static_package_helpers
from script_support import (
    EDGE_STATUS,
    JsonObject,
    ScriptFailure,
    atomic_json,
    fail_main,
    link_trace,
    require_file,
    require_network,
    run,
)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare_source(root: Path, work: Path, metadata: Path, source: Path) -> None:
    patches = root / "config/patches"
    seed_report = require_file(metadata / "patches.json", "prepare the Chromium Wayland source first")
    try:
        expected, _ = static_package_helpers.static_headless_source_receipt(root, seed_report)
    except (TypeError, ValueError) as error:
        raise ScriptFailure(str(error)) from error
    receipt = source / ".static-headless-source.json"
    if source.exists():
        if not receipt.is_file() or json.loads(receipt.read_text(encoding="utf-8")) != expected:
            raise ScriptFailure(f"static headless source inputs changed for {source}; preserve this work volume")
        return

    source.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="source-", dir=source.parent) as directory:
        pending = Path(directory) / "src"
        shutil.copytree(work / "src", pending, symlinks=True)
        for name in static_package_helpers.STATIC_HEADLESS_PATCHES:
            path = patches / name
            run(["/opt/laputa/bin/git", "-C", str(pending), "apply", str(path)])
        atomic_json(pending / receipt.name, expected)
        pending.replace(source)


def validate_retained_provenance(old: object, expected: JsonObject) -> JsonObject:
    if not isinstance(old, dict):
        raise ScriptFailure("retained link provenance is not a JSON object; relink required")
    revision = old.get("producer_revision")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ScriptFailure("retained link provenance has an invalid producer_revision; relink required")
    for key, value in expected.items():
        observed = old.get(key)
        if type(observed) is not type(value) or observed != value:
            raise ScriptFailure(f"retained link provenance mismatch for {key}; relink required")
    return old


def needs_relink(executable: Path, receipt: Path, trace: Path, expected_inputs: JsonObject) -> bool:
    if not executable.is_file():
        return False
    if not receipt.is_file() or not trace.is_file():
        return True
    try:
        executable_sha256 = digest(executable)
        recorded_output_sha256, _ = static_package_helpers.parse_static_headless_trace_output(trace, executable.name)
        if recorded_output_sha256 != executable_sha256:
            return True
        old = json.loads(receipt.read_text(encoding="utf-8"))
        validate_retained_provenance(
            old,
            {
                **expected_inputs,
                "executable_sha256": executable_sha256,
                "trace_sha256": digest(trace),
            },
        )
    except (OSError, ValueError, ScriptFailure):
        return True
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slice", choices=("s2", "s3"))
    args = parser.parse_args()
    require_network("none", "static headless build")
    if os.environ["CHROMIUM_ARCH"] != "amd64":
        raise ScriptFailure("static headless Chromium builds require amd64")
    revision = os.environ.get("CHROMIUM_SOURCE_REVISION", "")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ScriptFailure("CHROMIUM_SOURCE_REVISION must be the full producer Git revision")
    builder_image = os.environ.get("BUILDER_IMAGE_DIGEST", "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", builder_image):
        raise ScriptFailure("BUILDER_IMAGE_DIGEST must be a sha256 image digest")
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
    musl_image = os.environ["STATIC_MUSL_IMAGE"]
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
    source_receipt_sha256 = digest(source / ".static-headless-source.json")
    profile = static_package_helpers.static_headless_profile(root, lock, args.slice)

    gn = str(source / "buildtools/linux64/gn")
    run([gn, "gen", str(out), f"--root={source}", "--fail-on-unused-args", f"--args={profile}"])
    profile_sha256 = hashlib.sha256(profile.encode()).hexdigest()
    executable = out / "headless_shell"
    trace = evidence / "headless_shell.link"
    receipt = evidence / "provenance.json"
    expected_inputs: JsonObject = {
        "schema": 1,
        "slice": args.slice,
        "builder_image": builder_image,
        "musl_image": musl_image,
        "clang_sha256": toolchain["archive_sha256"],
        "source_receipt_sha256": source_receipt_sha256,
        "profile_sha256": profile_sha256,
    }
    if needs_relink(executable, receipt, trace, expected_inputs):
        executable.unlink(missing_ok=True)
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
        trace.write_text(
            static_package_helpers.bind_static_headless_trace(
                link_trace(build_output, executable.name),
                executable.name,
                executable_sha256,
            ),
            encoding="utf-8",
        )
        shutil.copy2(out / "headless_shell.rsp", evidence / "headless_shell.rsp")
        atomic_json(receipt, {
            **expected_inputs,
            "producer_revision": revision,
            "executable_sha256": executable_sha256,
            "trace_sha256": digest(trace),
            "duration_seconds": duration,
        })
    else:
        old = json.loads(require_file(receipt).read_text(encoding="utf-8"))
        try:
            recorded_output_sha256, _ = static_package_helpers.parse_static_headless_trace_output(
                require_file(trace),
                executable.name,
            )
        except ValueError as error:
            raise ScriptFailure(f"retained linker trace is invalid: {error}") from error
        if recorded_output_sha256 != executable_sha256:
            raise ScriptFailure("retained linker trace output digest does not match executable; relink required")
        validate_retained_provenance(
            old,
            {
                **expected_inputs,
                "executable_sha256": executable_sha256,
                "trace_sha256": digest(trace),
            },
        )
    print(f"static headless {args.slice}: {executable_sha256} in {duration:.1f}s")


if __name__ == "__main__":
    raise SystemExit(fail_main("static headless build", main))
