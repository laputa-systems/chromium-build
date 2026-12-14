"""Edit and revert sources in a disposable checkout and compare every object.

Run from the repository root against a cloned work root, never the primary one:

    python3 docs/qualification/2026-12-14-kache-macos/edits.py .work/reloc/macos-arm64 \
        --arm off:q-off-r --arm kache:q-fix-r:fx1:/path/to/kache --arm ccache:q-ccache-r:ccache1

The first arm is the uncached reference. Every arm's output directory must
already be built. Each state prints one JSON line per arm; a state is correct
when every arm's objects equal the reference's.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import subgraph

TARGETS = ["base", "third_party/boringssl"]
LEAF = "base/at_exit.cc"
HEADER = "base/at_exit.h"
GENERATED = "gen/base/debug/debugging_buildflags.h"


def emitted_probe(name: str) -> bytes:
    """A header addition that changes every including object, so a stale one
    cannot compare equal. Buildflag headers have no include guard of their own,
    and C and assembly files include them."""
    return (
        f"\n#if !defined({name}) && !defined(__ASSEMBLER__)\n#define {name}\n"
        f"__attribute__((used)) static int {name.lower()}(void) {{ return 1; }}\n#endif\n"
    ).encode()


def parse_arm(text: str) -> tuple[str, str, str | None, Path | None]:
    cache, out, *rest = text.split(":")
    store = rest[0] if rest else None
    kache = Path(rest[1]) if len(rest) > 1 else None
    return cache, out, store, kache


def build_state(
    layout: subgraph.backend.WorkLayout, arms: list[tuple[str, str, str | None, Path | None]], state: str
) -> bool:
    reference = subgraph.output_directory(layout, arms[0][1])
    correct = True
    for cache, out, store, kache in arms:
        environment = subgraph.environment_for(layout, cache, store, kache)
        report = subgraph.build(layout, out, environment, TARGETS, 6, state)
        if out != arms[0][1]:
            comparison = subgraph.compare(layout, layout, reference, subgraph.output_directory(layout, out))
            report["objects"] = {key: comparison[key] for key in ("compared", "identical", "differing", "deps_compared", "deps_differing")}
            correct &= comparison["compared"] > 0 and not comparison["differing"] and not comparison["deps_differing"]
        correct &= report["returncode"] == 0
        keys = ("label", "cache", "returncode", "wall_s", "edges", "kache_results", "ccache_delta", "objects")
        print(json.dumps({key: report[key] for key in keys if key in report}), flush=True)
    return correct


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("work_root", type=Path, help="disposable clone of the primary work root")
    parser.add_argument("--arm", action="append", required=True, type=parse_arm, help="CACHE:OUT[:STORE[:KACHE_DIR]]")
    arguments = parser.parse_args()
    layout = subgraph.backend.WorkLayout(arguments.work_root.resolve(), subgraph.REPO)
    if layout.root == subgraph.PRIMARY.resolve():
        parser.error("refusing to edit the primary work root")
    generated = [subgraph.output_directory(layout, out) / GENERATED for _cache, out, _store, _kache in arguments.arm]
    edits = [
        ("leaf edit", [layout.source / LEAF], b"\nnamespace base { int KcLeafProbe() { return 1; } }\n"),
        ("header edit", [layout.source / HEADER], emitted_probe("KC_HEADER_PROBE")),
        ("generated header edit", generated, emitted_probe("KC_GENERATED_PROBE")),
    ]
    failed = []
    for name, paths, addition in edits:
        pristine = [path.read_bytes() for path in paths]
        try:
            for path, data in zip(paths, pristine):
                path.write_bytes(data + addition)
            if not build_state(layout, arguments.arm, name):
                failed.append(name)
        finally:
            for path, data in zip(paths, pristine):
                path.write_bytes(data)
        if not build_state(layout, arguments.arm, f"{name} reverted"):
            failed.append(f"{name} reverted")
    print(json.dumps({"states": 2 * len(edits), "incorrect": failed}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
