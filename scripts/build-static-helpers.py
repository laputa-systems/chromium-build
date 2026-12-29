#!/usr/bin/env python3
"""Link the desktop setuid sandbox as a static PIE and record its link evidence."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import linux_product
import linux_runtime
from script_support import (
    ScriptFailure,
    atomic_json,
    command_path,
    fail_main,
    require_directory,
    require_file,
)

EDGE_STATUS = "@@chromium-build-edge@@ "


def link_trace(output: str, helper: str) -> str:
    traces = []
    current: list[str] | None = None
    for line in output.splitlines():
        if line.startswith(EDGE_STATUS):
            current = [] if line == f"{EDGE_STATUS}LINK ./{helper}" else None
            if current is not None:
                traces.append(current)
        elif current is not None:
            current.append(line)
    if len(traces) != 1 or not traces[0]:
        raise ScriptFailure(f"{helper}: expected one linker trace in the Ninja output, found {len(traces)}")
    inputs = {line.partition("(")[0] for line in traces[0]}
    for name in ("rcrt1.o", "crti.o", "crtn.o", "libc.a"):
        paths = {path for path in inputs if Path(path).name == name}
        if paths != {f"/opt/static-musl/usr/lib/{name}"}:
            raise ScriptFailure(f"{helper}: expected {name} from the pinned static musl sysroot, got {sorted(paths)}")
    return "\n".join(traces[0]) + "\n"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main() -> None:
    root = Path(os.environ.get("CHROMIUM_BUILD_ROOT", "/opt/chromium-build"))
    work = Path(os.environ.get("CHROMIUM_WORK_ROOT", "/work"))
    out = Path(os.environ["GN_OUT"])
    metadata = Path(os.environ.get("CHROMIUM_METADATA_ROOT", work / "metadata"))
    architecture = os.environ["CHROMIUM_ARCH"]
    revision = os.environ.get("CHROMIUM_SOURCE_REVISION", "")
    musl_image = os.environ["STATIC_MUSL_IMAGE"]
    ninja = os.environ.get("NINJA", "ninja")
    jobs = os.environ.get("JOBS", "1")
    if os.environ.get("NETWORK_MODE", "none") != "none":
        raise ScriptFailure("static helper links require NETWORK_MODE=none")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ScriptFailure("CHROMIUM_SOURCE_REVISION must be the full producer Git revision")
    if architecture != "amd64" and not (architecture == "arm64" and os.environ["CHROMIUM_PROFILE"] == linux_product.WORKSTATION_PROFILE):
        raise ScriptFailure("static helper links require amd64 or the arm64 Workstation profile")
    if not jobs.isdecimal() or int(jobs) <= 0:
        raise ScriptFailure("JOBS must be a positive integer")
    require_file(metadata / "gate-d-report.json", "Gate D has not passed")
    require_directory(out, f"missing GN output {out}")
    command_path(ninja)
    args = (out / "args.gn").read_text(encoding="utf-8")
    if not re.search(r'^static_musl_sysroot = "/opt/static-musl"$', args, re.MULTILINE):
        raise ScriptFailure("the GN output does not link helpers against the static musl sysroot")
    product = linux_product.resolve("chromium", architecture, os.environ["CHROMIUM_PROFILE"], root)
    lock = json.loads(product.inputs_lock.read_text(encoding="utf-8"))
    evidence = metadata / "static-helpers"
    shutil.rmtree(evidence, ignore_errors=True)
    evidence.mkdir(parents=True)
    helper = "chrome_sandbox"
    environment = dict(os.environ, NINJA_STATUS=EDGE_STATUS)
    (out / helper).unlink(missing_ok=True)
    result = subprocess.run(
        [ninja, "-C", str(out), "-d", "keeprsp", "-j", jobs, helper],
        env=environment,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    (evidence / f"{helper}.ninja.log").write_text(result.stdout, encoding="utf-8")
    if result.returncode:
        raise ScriptFailure(f"{helper}: Ninja failed; see {evidence / f'{helper}.ninja.log'}")
    trace = evidence / f"{helper}.link"
    trace.write_text(link_trace(result.stdout, helper), encoding="utf-8")
    shutil.copy2(out / f"{helper}.rsp", evidence / f"{helper}.rsp")
    info = linux_runtime.inspect_elf(out / helper, out)
    if info.machine not in linux_runtime.MACHINES[architecture]:
        raise ScriptFailure(f"{helper}: expected {architecture}, found {info.machine}")
    if info.interpreter is not None or info.needed:
        raise ScriptFailure(f"{helper}: expected a static executable, found {info.interpreter} {list(info.needed)}")
    proof = {"sha256": digest(out / helper), "trace_sha256": digest(trace)}
    print(f"static-helpers: {helper} {proof['sha256']}")
    atomic_json(
        evidence / "provenance.json",
        {
            "schema": 1,
            "source_revision": revision,
            "product": "chromium",
            "architecture": architecture,
            "musl_image": musl_image,
            "clang_sha256": lock["toolchain"]["architectures"][architecture]["archive_sha256"],
            "helpers": {helper: proof},
        },
    )
    print(f"static-helpers: link evidence in {evidence}")


if __name__ == "__main__":
    raise SystemExit(fail_main("static-helpers", main))
