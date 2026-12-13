#!/usr/bin/env python3
"""Build the pinned Expat and zlib archives for static headless Chromium."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tarfile
import tempfile
from pathlib import Path

from script_support import ScriptFailure, fail_main, run


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs-lock", type=Path, required=True)
    parser.add_argument("--jobs", type=int, required=True)
    args = parser.parse_args()
    if args.jobs <= 0:
        parser.error("--jobs must be positive")

    inputs = json.loads(args.inputs_lock.read_text(encoding="utf-8"))["runtime_sources"]["arm64"]
    cmake = "/opt/laputa/bin/cmake"
    sysroot = Path("/opt/static-musl/usr")
    libraries = (
        (
            "expat",
            "expat",
            "libexpat.a",
            (
                "-DEXPAT_SHARED_LIBS=OFF",
                "-DEXPAT_BUILD_TOOLS=OFF",
                "-DEXPAT_BUILD_EXAMPLES=OFF",
                "-DEXPAT_BUILD_TESTS=OFF",
                "-DEXPAT_BUILD_DOCS=OFF",
            ),
        ),
        (
            "zlib",
            "zlibstatic",
            "libz.a",
            ("-DZLIB_BUILD_TESTING=OFF", "-DZLIB_BUILD_SHARED=OFF", "-DZLIB_BUILD_STATIC=ON", "-DZLIB_INSTALL=OFF"),
        ),
    )
    with tempfile.TemporaryDirectory(prefix="static-headless-inputs-") as directory:
        work = Path(directory)
        for name, target, library, options in libraries:
            pin = inputs[name]
            archive = work / pin["filename"]
            run(["curl", "-fsSL", pin["url"], "-o", str(archive)])
            with archive.open("rb") as stream:
                actual_sha512 = hashlib.file_digest(stream, "sha512").hexdigest()
            if archive.stat().st_size != pin["size"] or actual_sha512 != pin["sha512"]:
                raise ScriptFailure(f"{archive.name}: pinned size or SHA-512 mismatch")
            with tarfile.open(archive) as bundle:
                bundle.extractall(work, filter="data")
            source = work / f"{name}-{pin['version']}"
            output = work / f"{name}-out"
            run([
                cmake, "-S", str(source), "-B", str(output), "-G", "Ninja",
                "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                *options,
            ])
            run([cmake, "--build", str(output), "--parallel", str(args.jobs), "--target", target])
            shutil.copy2(output / library, sysroot / "lib" / library)
            if name == "expat":
                headers = sysroot / "include/expat"
                headers.mkdir(parents=True, exist_ok=True)
                for header in ("expat.h", "expat_external.h"):
                    shutil.copy2(source / "lib" / header, headers / header)


if __name__ == "__main__":
    raise SystemExit(fail_main("static headless inputs", main))
