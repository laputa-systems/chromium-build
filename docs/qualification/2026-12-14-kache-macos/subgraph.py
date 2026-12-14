"""Build and compare real Ninja subgraphs with the macOS backend's environment.

Run from the repository root with the work root already configured:

    python3 docs/qualification/2026-12-14-kache-macos/subgraph.py gen q-kache --cache kache --store s1
    python3 docs/qualification/2026-12-14-kache-macos/subgraph.py build q-kache --cache kache --store s1 base
    python3 docs/qualification/2026-12-14-kache-macos/subgraph.py compare q-off q-kache

`--work-root` selects another work root, for a relocated checkout. `--store`
names a private cache store under the primary work root. `provision` installs
the pinned Kache pair into another work root, which needs the network.
`build` prints one JSON report and exits with Ninja's status.
"""

import argparse
import collections
import hashlib
import json
import os
import re
import resource
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))

import macos_backend as backend
import macos_kache

PRIMARY = REPO / ".work" / "macos-arm64"


def environment_for(
    layout: backend.WorkLayout, cache: str, store: str | None, kache_directory: Path | None = None
) -> dict[str, str]:
    os.environ["MACOS_COMPILER_CACHE"] = cache
    environment = backend.isolated_environment(layout)
    environment, _llvm, _xcode = backend.toolchain_environment(layout, layout.source, environment)
    backend.require_sandboxed_environment(environment)
    if store and cache == backend.CompilerCache.KACHE:
        primary = backend.WorkLayout(PRIMARY, REPO)
        directory = primary.cache / "q-stores" / store
        directory.mkdir(parents=True, exist_ok=True)
        environment["KACHE_CACHE_DIR"] = str(directory)
        runtime = Path(f"{macos_kache.runtime_directory(primary)}-{store}")
        runtime.mkdir(mode=0o700, exist_ok=True)
        environment["KACHE_RUNTIME_DIR"] = str(runtime)
    if store and cache == backend.CompilerCache.CCACHE:
        directory = backend.WorkLayout(PRIMARY, REPO).cache / "q-stores" / store
        (directory / "tmp").mkdir(parents=True, exist_ok=True)
        environment["CCACHE_DIR"] = str(directory)
        environment["CCACHE_TEMPDIR"] = str(directory / "tmp")
    if kache_directory:
        environment["CHROMIUM_COMPILER_CACHE_WRAPPER"] = str(kache_directory.resolve() / "kache")
    return environment


def output_directory(layout: backend.WorkLayout, name: str) -> Path:
    return layout.root / "out" / name


def generate(layout: backend.WorkLayout, name: str, environment: dict[str, str], extra_args: list[str]) -> None:
    args = (PRIMARY / "metadata" / "macos-release.args.gn").read_text(encoding="utf-8")
    args = args.replace(f"{PRIMARY}/", f"{layout.root}/")
    wrapper = environment.get("CHROMIUM_COMPILER_CACHE_WRAPPER", "")
    args, count = re.subn(r"(?m)^cc_wrapper = .*$", lambda _: f"cc_wrapper = {json.dumps(wrapper)}", args)
    if count != 1:
        raise SystemExit(f"expected one cc_wrapper line in the configured args, found {count}")
    output = output_directory(layout, name)
    output.mkdir(parents=True, exist_ok=True)
    (output / "args.gn").write_text(args + "".join(f"{line}\n" for line in extra_args), encoding="utf-8")
    gn = layout.source / "buildtools" / "mac" / "gn"
    backend.command_output([str(gn), "gen", str(output), "--fail-on-unused-args"], env=environment, cwd=layout.source)


def ninja_path(layout: backend.WorkLayout) -> Path:
    return layout.source / "third_party" / "ninja" / "ninja"


def event_log(environment: dict[str, str]) -> Path:
    return Path(environment["KACHE_RUNTIME_DIR"]) / "events.jsonl"


def ccache_counters(environment: dict[str, str]) -> dict[str, int]:
    result = backend.command_output([environment["CHROMIUM_COMPILER_CACHE_WRAPPER"], "--print-stats"], env=environment)
    return {key: int(value) for key, value in (line.split("\t", 1) for line in result.stdout.splitlines())}


def build(
    layout: backend.WorkLayout, name: str, environment: dict[str, str], targets: list[str], jobs: int, label: str
) -> dict[str, object]:
    cache = environment.get("CHROMIUM_COMPILER_CACHE_KIND", "off")
    output = output_directory(layout, name)
    ninja_log = output / ".ninja_log"
    log_start = ninja_log.stat().st_size if ninja_log.is_file() else 0
    events_start = 0
    if cache == backend.CompilerCache.KACHE:
        events_start = event_log(environment).stat().st_size if event_log(environment).is_file() else 0
    counters_start = ccache_counters(environment) if cache == backend.CompilerCache.CCACHE else {}
    load_start = os.getloadavg()
    usage_start = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic()
    command = [*backend.sandbox_prefix_for_env(environment), str(ninja_path(layout)), "-C", str(output), "-j", str(jobs), *targets]
    console = output / "q-console.log"
    with console.open("w", encoding="utf-8") as stream:
        returncode = subprocess.run(command, env=environment, cwd=layout.source, stdout=stream, stderr=subprocess.STDOUT, check=False).returncode
    wall = time.monotonic() - started
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)

    edges = collections.Counter()
    if ninja_log.is_file():
        with ninja_log.open("rb") as stream:
            stream.seek(log_start if ninja_log.stat().st_size >= log_start else 0)
            for line in stream.read().decode().splitlines():
                fields = line.split("\t")
                if len(fields) == 5:
                    edges[Path(fields[3]).suffix or "(none)"] += 1
    report = {
        "label": label,
        "out": name,
        "cache": cache,
        "targets": targets,
        "jobs": jobs,
        "returncode": returncode,
        "wall_s": round(wall, 1),
        "cpu_user_s": round(usage.ru_utime - usage_start.ru_utime, 1),
        "cpu_sys_s": round(usage.ru_stime - usage_start.ru_stime, 1),
        "load_start": [round(value, 1) for value in load_start],
        "load_end": [round(value, 1) for value in os.getloadavg()],
        "edges": dict(edges.most_common()),
        "handoff_warnings": console.read_text(encoding="utf-8", errors="replace").count("daemon handoff failed"),
    }
    if cache == backend.CompilerCache.KACHE:
        results = collections.Counter()
        reasons = collections.Counter()
        startup = []
        if event_log(environment).is_file():
            with event_log(environment).open("rb") as stream:
                stream.seek(events_start if event_log(environment).stat().st_size >= events_start else 0)
                for line in stream.read().decode().splitlines():
                    event = json.loads(line)
                    results[event["result"]] += 1
                    startup.append(event.get("startup_ms", 0))
                    if event.get("passthrough_reason"):
                        reasons[event["passthrough_reason"]] += 1
        startup.sort()
        report["kache_results"] = dict(results)
        report["passthrough_reasons"] = dict(reasons)
        report["median_startup_ms"] = startup[len(startup) // 2] if startup else None
    if cache == backend.CompilerCache.CCACHE:
        after = ccache_counters(environment)
        report["ccache_delta"] = {
            key: after[key] - counters_start.get(key, 0)
            for key in after
            if after[key] != counters_start.get(key, 0) and not key.startswith(("stats_", "local_storage_", "files_", "cache_size"))
        }
    return report


def object_digests(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in directory.rglob("*.o")
    }


def recorded_dependencies(layout: backend.WorkLayout, directory: Path) -> dict[str, list[str]]:
    result = subprocess.run(
        [str(ninja_path(layout)), "-C", str(directory), "-t", "deps"], capture_output=True, text=True, errors="surrogateescape", check=True
    )
    dependencies = {}
    for block in result.stdout.split("\n\n"):
        lines = block.splitlines()
        if lines:
            dependencies[lines[0].split(": #deps", 1)[0]] = sorted(line.strip() for line in lines[1:])
    return dependencies


def compare(
    layout: backend.WorkLayout, right_layout: backend.WorkLayout, left: Path, right: Path
) -> dict[str, object]:
    first, second = object_digests(left), object_digests(right)
    left_deps, right_deps = recorded_dependencies(layout, left), recorded_dependencies(right_layout, right)
    shared_deps = left_deps.keys() & right_deps.keys()
    common = first.keys() & second.keys()
    differing = sorted(name for name in common if first[name] != second[name])
    return {
        "left": str(left),
        "right": str(right),
        "compared": len(common),
        "identical": len(common) - len(differing),
        "differing": len(differing),
        "only_left": len(first.keys() - second.keys()),
        "only_right": len(second.keys() - first.keys()),
        "examples": differing[:5],
        "deps_compared": len(shared_deps),
        "deps_differing": sum(left_deps[name] != right_deps[name] for name in shared_deps),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work-root", type=Path, default=PRIMARY, help="work root holding the source tree")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, summary in (("gen", "generate an output directory"), ("build", "build Ninja targets and report")):
        command = commands.add_parser(name, help=summary)
        command.add_argument("out", help="output directory name under <work root>/out")
        command.add_argument("--cache", choices=["off", "ccache", "kache"], required=True, help="compiler cache")
        command.add_argument("--store", help="private cache store name; default is the work root's own store")
        command.add_argument("--kache", type=Path, help="directory of an unpinned kache build, for comparison arms only")
        if name == "gen":
            command.add_argument("--arg", action="append", default=[], help="extra args.gn line")
        else:
            command.add_argument("targets", nargs="+", help="Ninja targets")
            command.add_argument("--jobs", type=int, default=6, help="Ninja job count (default: 6)")
            command.add_argument("--label", default="", help="label copied into the report")
    commands.add_parser("provision", help="install the pinned Kache pair into --work-root")
    comparison = commands.add_parser("compare", help="compare the object files of two output directories")
    comparison.add_argument("left", help="output directory name under --work-root")
    comparison.add_argument("right", help="output directory name")
    comparison.add_argument("--right-root", type=Path, help="work root holding the right output directory")
    arguments = parser.parse_args()

    layout = backend.WorkLayout(arguments.work_root.resolve(), REPO)
    if arguments.command == "compare":
        right = backend.WorkLayout((arguments.right_root or arguments.work_root).resolve(), REPO)
        left_directory = output_directory(layout, arguments.left)
        print(json.dumps(compare(layout, right, left_directory, output_directory(right, arguments.right))))
        return 0
    if arguments.command == "provision":
        macos_kache.provision(layout, backend.isolated_environment(layout, network="fetch", compiler_cache="off"))
        return 0
    environment = environment_for(layout, arguments.cache, arguments.store, arguments.kache)
    if arguments.command == "gen":
        generate(layout, arguments.out, environment, arguments.arg)
        return 0
    report = build(layout, arguments.out, environment, arguments.targets, arguments.jobs, arguments.label)
    print(json.dumps(report))
    return report["returncode"]


if __name__ == "__main__":
    raise SystemExit(main())
