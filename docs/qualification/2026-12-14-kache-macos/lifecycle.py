"""Exercise concurrency, interruption, store damage and a full disk on real subgraphs.

Run from the repository root after an uncached build of the reference output:

    python3 docs/qualification/2026-12-14-kache-macos/lifecycle.py q-off-1

Each scenario prints one JSON line. A scenario is correct when every build it
needs succeeds and every object equals the uncached reference object.
"""

import argparse
import concurrent.futures
import errno
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import probes
import subgraph

TARGETS = ["third_party/boringssl"]
GN_ARGS = ["use_clang_modules=false", "enable_precompiled_headers=false"]


class Lab:
    def __init__(self, layout: subgraph.backend.WorkLayout, reference: str, kache: Path | None) -> None:
        self.kache = kache
        self.layout = layout
        self.reference = reference

    def output(self, name: str, store: str, extra: Sequence[str] = ()) -> dict[str, str]:
        environment = subgraph.environment_for(self.layout, "kache", store, self.kache)
        shutil.rmtree(subgraph.output_directory(self.layout, name), ignore_errors=True)
        subgraph.generate(self.layout, name, environment, [*GN_ARGS, *extra])
        return environment

    def empty_store(self, store: str) -> None:
        shutil.rmtree(self.layout.cache / "q-stores" / store, ignore_errors=True)

    def against_reference(self, name: str) -> tuple[bool, dict[str, object]]:
        directory = subgraph.output_directory(self.layout, name)
        comparison = subgraph.compare(self.layout, self.layout, subgraph.output_directory(self.layout, self.reference), directory)
        ok = comparison["compared"] > 0 and not comparison["differing"] and not comparison["only_right"] and not comparison["deps_differing"]
        return ok, {key: comparison[key] for key in ("compared", "identical", "differing", "deps_compared", "deps_differing")}

    def build(self, name: str, environment: dict[str, str], jobs: int = 6) -> dict[str, object]:
        return subgraph.build(self.layout, name, environment, TARGETS, jobs, "lifecycle")


def emit(check: str, correct: bool, **details: object) -> dict[str, object]:
    report = {"check": check, "correct": correct, **details}
    print(json.dumps(report), flush=True)
    return report


def store_processes(lab: Lab) -> list[str]:
    result = subprocess.run(["/bin/ps", "-axo", "pid=,command="], capture_output=True, text=True, errors="replace", check=True)
    owned = str(lab.kache.resolve() if lab.kache else lab.layout.tools / "kache")
    return [line.strip() for line in result.stdout.splitlines() if line.split(None, 1)[1].startswith(owned)]


def concurrent_builds(lab: Lab) -> dict[str, object]:
    lab.empty_store("n1")
    environments = {name: lab.output(name, "n1") for name in ("q-con-a", "q-con-b")}
    log = subgraph.event_log(environments["q-con-a"])
    start = len(log.read_text(encoding="utf-8").splitlines()) if log.is_file() else 0
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        futures = {name: pool.submit(lab.build, name, environment, 3) for name, environment in environments.items()}
        builds = {name: future.result() for name, future in futures.items()}
    events = [json.loads(line) for line in subgraph.event_log(environments["q-con-a"]).read_text(encoding="utf-8").splitlines()[start:]]
    observed = {}
    for event in events:
        observed[event["result"]] = observed.get(event["result"], 0) + 1
    comparisons = {name: lab.against_reference(name) for name in environments}
    return emit(
        "two overlapping subgraph builds, one empty store",
        all(build["returncode"] == 0 for build in builds.values()) and all(ok for ok, _ in comparisons.values()),
        results=observed,
        wall_s={name: build["wall_s"] for name, build in builds.items()},
        objects={name: detail for name, (_, detail) in comparisons.items()},
    )


def interrupted_build(lab: Lab, sent: signal.Signals, store: str, name: str) -> dict[str, object]:
    lab.empty_store(store)
    environment = lab.output(name, store)
    output = subgraph.output_directory(lab.layout, name)
    command = [*subgraph.backend.sandbox_prefix_for_env(environment), str(subgraph.ninja_path(lab.layout)), "-C", str(output), "-j", "6", *TARGETS]
    with (output / "q-interrupted.log").open("w", encoding="utf-8") as stream:
        process = subprocess.Popen(command, env=environment, cwd=lab.layout.source, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            deadline = time.monotonic() + 600
            while process.poll() is None and time.monotonic() < deadline and sum(1 for _ in output.rglob("*.o")) < 120:
                time.sleep(0.2)
            interrupted_at = sum(1 for _ in output.rglob("*.o"))
            running = process.poll() is None
            if running:
                os.killpg(process.pid, sent)
            process.wait(timeout=120)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
    time.sleep(3)
    survivors = subprocess.run(["/usr/bin/pgrep", "-g", str(process.pid)], capture_output=True, text=True, check=False).stdout.split()
    resumed = lab.build(name, environment)
    ok, detail = lab.against_reference(name)
    fresh = f"{name}-fresh"
    again = lab.build(fresh, lab.output(fresh, store))
    fresh_ok, fresh_detail = lab.against_reference(fresh)
    return emit(
        f"{sent.name} during a cold build, then resume and rebuild from the store",
        running and not survivors and resumed["returncode"] == 0 and ok and again["returncode"] == 0 and fresh_ok,
        objects_at_signal=interrupted_at,
        exit_after_signal=process.returncode,
        surviving_processes=survivors,
        resumed=detail,
        rebuilt_from_store=fresh_detail,
        rebuilt_results=again.get("kache_results"),
    )


def damaged_store(lab: Lab) -> dict[str, object]:
    lab.empty_store("d1")
    fixture = probes.Fixture(lab.layout, lab.reference, "kache", "d1", lab.kache)
    first = fixture.compile("cold before damage", "miss")
    blobs = [path for path in (lab.layout.cache / "q-stores" / "d1" / "store" / "blobs").rglob("*") if path.is_file()]
    for blob in blobs:
        data = blob.read_bytes()
        blob.chmod(0o600)
        blob.write_bytes(bytes([data[0] ^ 0xFF]) + data[1:] if data else b"x")
    second = fixture.compile("every stored blob damaged", "miss")
    third = fixture.compile("after repair", "local_hit")
    return emit(
        "damaged store blobs",
        bool(blobs) and all(report["correct"] for report in (first, second, third)),
        blobs_damaged=len(blobs),
        observed=[report["observed"] for report in (first, second, third)],
    )


def full_disk(lab: Lab, scratch: Path) -> list[dict[str, object]]:
    image, mount = scratch / "small.dmg", scratch / "volume"
    mount.mkdir(parents=True)
    subprocess.run(["/usr/bin/hdiutil", "create", "-quiet", "-size", "64m", "-fs", "APFS", "-volname", "kcq", str(image)], check=True)
    subprocess.run(["/usr/bin/hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", str(mount), str(image)], check=True)
    reports = []
    try:
        for spare, name in ((4 * 1024 * 1024, "q-full-a"), (0, "q-full-b")):
            environment = lab.output(name, "f1")
            environment["KACHE_CACHE_DIR"] = str(mount / name)
            (mount / name).mkdir()
            filler = mount / "filler"
            chunks = max(0, shutil.disk_usage(mount).free - spare) // 65536 + (0 if spare else 4096)
            with filler.open("wb", buffering=0) as stream:
                try:
                    for _ in range(chunks):
                        stream.write(os.urandom(65536))
                except OSError as error:
                    if error.errno != errno.ENOSPC:
                        raise
            free_before = shutil.disk_usage(mount).free
            result = lab.build(name, environment)
            ok, detail = lab.against_reference(name)
            reports.append(emit(
                f"store volume with {free_before // 1024} KiB free",
                result["returncode"] == 0 and ok,
                results=result.get("kache_results"),
                objects=detail,
            ))
            filler.unlink()
    finally:
        subprocess.run(["/usr/bin/hdiutil", "detach", "-quiet", "-force", str(mount)], check=True)
    return reports


def bounded_eviction(lab: Lab) -> dict[str, object]:
    """Kache keeps an entry whose removal frees no disk, so the limit binds only
    once the build outputs that share its blocks are gone."""

    lab.empty_store("e1")
    directory = lab.layout.cache / "q-stores" / "e1"
    limit = 4 * 1024 * 1024
    bound = limit * 11 // 10

    def stored_bytes() -> int:
        return sum(path.stat().st_size for path in (directory / "store" / "blobs").rglob("*") if path.is_file())

    def sweep_record() -> dict[str, object]:
        record = json.loads((directory / "gc_stats.json").read_text(encoding="utf-8"))
        return {key: record[key] for key in ("source", "entries_evicted", "entries_unreclaimable", "bytes_held")}

    environment = lab.output("q-evict", "e1")
    filled = lab.build("q-evict", environment)
    # Kache checks the size limit after a store, at most every five minutes.
    time.sleep(330)
    trigger = probes.Fixture(lab.layout, lab.reference, "kache", "e1", lab.kache)
    trigger.environment["KACHE_MAX_SIZE"] = environment["KACHE_MAX_SIZE"] = "4MiB"
    stored = trigger.compile("store that triggers the sweep", "miss")
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and (not (directory / "gc_stats.json").is_file() or store_processes(lab)):
        time.sleep(1)
    automatic = sweep_record()
    held = stored_bytes()

    shutil.rmtree(subgraph.output_directory(lab.layout, "q-evict"))
    subgraph.backend.command_output(
        [environment["CHROMIUM_COMPILER_CACHE_WRAPPER"], "gc"], env=environment, cwd=lab.layout.source
    )
    swept = stored_bytes()

    again = lab.build("q-evict", lab.output("q-evict", "e1"))
    ok, detail = lab.against_reference("q-evict")
    return emit(
        "store limit far below what the build stores",
        filled["returncode"] == 0 and stored["correct"] and automatic["source"] == "auto" and swept <= bound and again["returncode"] == 0 and ok,
        limit_bytes=limit,
        automatic_sweep=automatic,
        blob_bytes_with_output_present=held,
        blob_bytes_after_gc_without_output=swept,
        rebuilt_results=again.get("kache_results"),
        objects=detail,
    )


SCENARIOS: dict[str, Callable[[Lab, Path], list[dict[str, object]]]] = {
    "interrupt": lambda lab, _: [
        interrupted_build(lab, signal.SIGINT, "x1", "q-int"),
        interrupted_build(lab, signal.SIGKILL, "x2", "q-kill"),
    ],
    "concurrency": lambda lab, _: [concurrent_builds(lab)],
    "damage": lambda lab, _: [damaged_store(lab)],
    "full-disk": full_disk,
    "eviction": lambda lab, _: [bounded_eviction(lab)],
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("reference", help="uncached output directory already holding these targets")
    parser.add_argument("--kache", type=Path, help="directory of an unpinned kache build; default is the pinned release")
    parser.add_argument("--only", action="append", choices=list(SCENARIOS), help="run one scenario; repeatable")
    arguments = parser.parse_args()
    layout = subgraph.backend.WorkLayout(subgraph.PRIMARY, subgraph.REPO)
    lab = Lab(layout, arguments.reference, arguments.kache)
    scratch = layout.root.parent / "lifecycle-scratch"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True)
    try:
        reports = [report for name in arguments.only or SCENARIOS for report in SCENARIOS[name](lab, scratch)]
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    time.sleep(3)
    leaked = store_processes(lab)
    reports.append(emit("no kache process left running", not leaked, processes=leaked))
    failed = [report["check"] for report in reports if not report["correct"]]
    print(json.dumps({"scenarios": len(reports), "incorrect": failed}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
