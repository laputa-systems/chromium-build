"""Check invalidation and reuse on fixtures compiled with a real Chromium command.

Run from the repository root after `subgraph.py gen OUT --cache off`:

    python3 docs/qualification/2026-12-14-kache-macos/probes.py OUT

Every step compiles through the cache and then with the bare compiler into the
same paths. A step is correct only when the two objects are identical. Each step
prints one JSON line (Kache reports a recompile whose output it already held as
`dup`, which counts as a miss); the exit status is 1 when any step is incorrect or did not
reuse as expected.
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import subgraph

TEMPLATE_OBJECT = "obj/base/base/at_exit.o"
FIXTURE = """#include <cstdio>
#include <string>
#include "probe.h"
#ifndef KC_VALUE
#define KC_VALUE 1
#endif
int kc_probe() { return KC_VALUE * KC_HEADER_VALUE + static_cast<int>(std::string(__FILE__).size()); }
"""


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Fixture:
    def __init__(
        self, layout: subgraph.backend.WorkLayout, out_name: str, cache: str, store: str, kache: Path | None = None
    ) -> None:
        self.layout = layout
        self.cache = cache
        self.out = subgraph.output_directory(layout, out_name)
        self.environment = subgraph.environment_for(layout, cache, store, kache)
        self.root = self.out / "kc5" / store
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True)
        self.relative = self.root.relative_to(self.out).as_posix()
        self.write("probe.cc", FIXTURE)
        self.write("probe.h", "#define KC_HEADER_VALUE 1\n")
        self.template = self.real_command()

    def write(self, name: str, text: str) -> None:
        (self.root / name).write_text(text, encoding="utf-8")

    def real_command(self) -> list[str]:
        result = subprocess.run(
            [str(subgraph.ninja_path(self.layout)), "-C", str(self.out), "-t", "commands", "-s", TEMPLATE_OBJECT],
            capture_output=True, text=True, errors="surrogateescape", check=True,
        )
        words = shlex.split(result.stdout.strip().splitlines()[-1])
        return words[next(index for index, word in enumerate(words) if word.endswith("clang++")):]

    def command(
        self, output: str, extra: Sequence[str] = (), replace: Mapping[str, str] | None = None
    ) -> list[str]:
        words = list(self.template)
        for flag, value in (("-c", f"{self.relative}/probe.cc"), ("-o", f"{self.relative}/{output}.o"), ("-MF", f"{self.relative}/{output}.d")):
            words[words.index(flag) + 1] = value
        for old, new in (replace or {}).items():
            words = [word.replace(old, new) for word in words]
        return words + list(extra)

    def events(self) -> list[str]:
        path = subgraph.event_log(self.environment) if self.cache == subgraph.backend.CompilerCache.KACHE else None
        return path.read_text(encoding="utf-8").splitlines() if path and path.is_file() else []

    def run(self, words: list[str], wrapped: bool) -> subprocess.CompletedProcess[str]:
        prefix = subgraph.backend.sandbox_prefix_for_env(self.environment)
        wrapper = [self.environment["CHROMIUM_COMPILER_CACHE_WRAPPER"]] if wrapped else []
        return subprocess.run([*prefix, *wrapper, *words], cwd=self.out, env=self.environment, capture_output=True, text=True, check=False)

    def outputs(self, output: str) -> tuple[bytes | None, ...]:
        paths = self.root / f"{output}.o", self.root / f"{output}.d"
        return tuple(path.read_bytes() if path.is_file() else None for path in paths)

    def compile(
        self,
        step: str,
        expected: str | None,
        extra: Sequence[str] = (),
        replace: Mapping[str, str] | None = None,
    ) -> dict[str, object]:
        words = self.command("probe", extra, replace)
        for suffix in ("o", "d"):
            (self.root / f"probe.{suffix}").unlink(missing_ok=True)
        clean = self.run(words, wrapped=False)
        clean_outputs = self.outputs("probe")
        for suffix in ("o", "d"):
            (self.root / f"probe.{suffix}").unlink(missing_ok=True)
        before = len(self.events())
        cached = self.run(words, wrapped=True)
        cached_outputs = self.outputs("probe")
        events = [json.loads(line) for line in self.events()[before:]]
        observed = ",".join(event["result"] for event in events) or "unrecorded"
        report = {
            "check": step,
            "cache": self.cache,
            "expected": expected,
            "observed": observed,
            "reason": next((event.get("passthrough_reason") or event.get("miss_reason") for event in events), None),
            "exit": [clean.returncode, cached.returncode],
            "object_identical": clean_outputs[0] == cached_outputs[0],
            "depfile_identical": clean_outputs[1] == cached_outputs[1],
            "object": hashlib.sha256(cached_outputs[0] or b"").hexdigest()[:16],
            "embeds_work_root": str(self.layout.root).encode() in (cached_outputs[0] or b""),
        }
        report["correct"] = clean.returncode == cached.returncode and report["object_identical"] and report["depfile_identical"]
        report["as_expected"] = self.cache != subgraph.backend.CompilerCache.KACHE or expected is None or observed.replace("dup", "miss") == expected
        print(json.dumps(report), flush=True)
        return report


def invalidation(fixture: Fixture) -> list[dict[str, object]]:
    reports = [
        fixture.compile("cold", "miss"),
        fixture.compile("identical", "local_hit"),
        fixture.compile("new define", "miss", ["-DKC_VALUE=2"]),
        fixture.compile("define removed", "local_hit"),
    ]
    fixture.write("probe.h", "#define KC_HEADER_VALUE 7\n")
    reports.append(fixture.compile("header edit", "miss"))
    fixture.write("probe.h", "#define KC_HEADER_VALUE 1\n")
    reports.append(fixture.compile("header revert", "local_hit"))

    fixture.write("flags.rsp", "-DKC_VALUE=3\n")
    response = [f"@{fixture.relative}/flags.rsp"]
    reports.append(fixture.compile("response file", None, response))
    reports.append(fixture.compile("response file repeated", "local_hit", response))
    fixture.write("flags.rsp", "-DKC_VALUE=4\n")
    reports.append(fixture.compile("response file edited", None, response))

    fixture.write("probe.cc", "this is not C++\n")
    reports.append(fixture.compile("compile error", None))
    reports.append(fixture.compile("compile error again", None))
    fixture.write("probe.cc", FIXTURE)
    reports.append(fixture.compile("after compile error", "local_hit"))
    return reports


def writable_clone(source: Path, destination: Path) -> None:
    subprocess.run(["/bin/cp", "-cRp", str(source), str(destination)], check=True)
    subprocess.run(["/bin/chmod", "-R", "u+w", str(destination)], check=True)


def sdk_change(fixture: Fixture, scratch: Path) -> list[dict[str, object]]:
    sysroot = fixture.template[fixture.template.index("-isysroot") + 1]
    original = (fixture.out / sysroot).resolve()
    clone = scratch / original.name
    writable_clone(original, clone)
    moved = {sysroot: os.path.relpath(clone, fixture.out)}
    reports = [fixture.compile("SDK at another path", None, replace=moved)]
    header = clone / "usr" / "include" / "stdio.h"
    pristine = header.read_bytes()
    header.write_bytes(pristine + b"\n#ifndef KC_SDK_PROBE\n#define KC_SDK_PROBE\n__attribute__((used)) static int kc_sdk_probe(void) { return 1; }\n#endif\n")
    reports.append(fixture.compile("SDK header changed in place", "miss", replace=moved))
    header.write_bytes(pristine)
    reports.append(fixture.compile("SDK header restored", "local_hit", replace=moved))
    return reports


def compiler_change(fixture: Fixture, scratch: Path) -> list[dict[str, object]]:
    driver = fixture.template[0]
    toolchain = (fixture.out / driver).parent.parent.resolve()
    clone = scratch / "llvm"
    writable_clone(toolchain, clone)
    moved = {driver: os.path.relpath(clone / "bin" / "clang++", fixture.out)}
    reports = [fixture.compile("compiler copy at another path", None, replace=moved)]
    binary = (clone / "bin" / "clang++").resolve()
    before = digest(binary)
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--identifier", "kc.probe", str(binary)], check=True, capture_output=True)
    if digest(binary) == before:
        raise SystemExit("re-signing did not change the compiler bytes")
    reports.append(fixture.compile("compiler bytes changed, same version", "miss", replace=moved))
    return reports


def coalescing(fixture: Fixture, copies: int) -> list[dict[str, object]]:
    fixture.write("probe.h", "#define KC_HEADER_VALUE 11\n")
    before = len(fixture.events())
    with concurrent.futures.ThreadPoolExecutor(copies) as pool:
        results = list(pool.map(lambda index: fixture.run(fixture.command(f"same{index}"), wrapped=True), range(copies)))
    events = [json.loads(line) for line in fixture.events()[before:]]
    objects = {fixture.outputs(f"same{index}")[0] for index in range(copies)}
    observed = {}
    for event in events:
        observed[event["result"]] = observed.get(event["result"], 0) + 1
    report = {
        "check": f"{copies} identical compiles at once",
        "cache": fixture.cache,
        "observed": observed,
        "compiler_runs": sum(event.get("compiler_runs", 0) for event in events),
        "correct": all(result.returncode == 0 for result in results) and len(objects) == 1 and None not in objects,
        "as_expected": fixture.cache != subgraph.backend.CompilerCache.KACHE or observed.get("miss", 0) == 1,
    }
    print(json.dumps(report), flush=True)
    return [report]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", help="output directory generated with --cache off")
    parser.add_argument("--cache", choices=["ccache", "kache"], default="kache", help="compiler cache under test (default: kache)")
    parser.add_argument("--kache", type=Path, help="directory of an unpinned kache build; default is the pinned release")
    parser.add_argument("--store", default="p1", help="private cache store name; it is emptied first (default: p1)")
    arguments = parser.parse_args()

    layout = subgraph.backend.WorkLayout(subgraph.PRIMARY, subgraph.REPO)
    shutil.rmtree(layout.cache / "q-stores" / arguments.store, ignore_errors=True)
    scratch = layout.root.parent / f"probe-scratch-{arguments.store}"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True)
    fixture = Fixture(layout, arguments.out, arguments.cache, arguments.store, arguments.kache)
    try:
        reports = invalidation(fixture)
        reports += sdk_change(fixture, scratch)
        reports += compiler_change(fixture, scratch)
        reports += coalescing(fixture, 6)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    incorrect = [report["check"] for report in reports if not report["correct"]]
    unexpected = [report["check"] for report in reports if not report["as_expected"]]
    print(json.dumps({"steps": len(reports), "incorrect": incorrect, "unexpected_reuse": unexpected}))
    return 1 if incorrect or unexpected else 0


if __name__ == "__main__":
    sys.exit(main())
