# Kache on macOS arm64, 2026-12-14

Qualification record for the Kache campaign slices KC1, KC2, KC4 and KC5 on the
macOS backend. It answers one question: can Kache replace ccache for this build
yet? It cannot. The pinned Kache release is not fit, and the fixes that make it
correct are not released.

Host: Apple M1 Max, 10 cores, 64 GiB, macOS 27.2.1, APFS. The host was shared
with another build. Every timing here is one sample on a busy host, so read the
timings as preliminary and the hit, miss and object counts as the evidence.

Inputs: Chromium 156.0.8078.47, the bundled clang 24.0.0git at
`86922d51225db089fffb99475eefc4904f79e3c8`, profile `macos-release`, Ninja
`-j6`.

## Results

| Question | Result |
| --- | --- |
| Pinned release `d7e00e2c`, retained profile | Passes C++ compiles through and changes output |
| Kache with five fixes, retained profile (Clang modules on) | Correct; caches only the assembly units |
| Kache with five fixes, modules off | Correct; 2,032 of 2,032 hits in a fresh output directory |
| Warm rebuild against ccache, modules off | 87 s against 36 s; misses the campaign target |
| Cold build against cache off, modules off | 302 s against 218 s; misses the campaign target |

"Kache with five fixes" is a local build of `joshuarli/kache` with every branch
under [Kache defects](#kache-defects) merged. It is not a release, and the tool
lock does not pin it.

## KC1: inventory

`ninja -t commands chrome` for `macos-release` lists 56,641 commands:

| Commands | Count |
| --- | --- |
| C, C++, Objective-C, Objective-C++ and assembly compiles | 46,511 |
| Python actions | 7,189 |
| Archives | 1,889 |
| `ln` and `rm` | 721 |
| Rust (`rustc_wrapper.py`) | 288 |
| Links | 43 |

The compiles are 37,508 `.cc`, 5,534 `.cpp`, 2,530 `.c`, 673 `.mm`, 246 `.S`,
11 `.cxx`, 7 `.m` and 2 module emits. 46,265 of them (99.5%) pass `-fmodules`,
and 41,639 name a prebuilt module with `-fmodule-file=`. None includes a PCH.
The commands contain no response files, split DWARF, coverage or profile
outputs; the only compile sidecar is the depfile.

Rust compiles are not cacheable here. GN's `rustc_wrapper` is Chromium's own
Python script, and no GN argument inserts a compiler cache in front of `rustc`.
`rust_compiler_prefix` is an empty default in the Apple and GCC toolchain files
and nothing sets it. A Cargo `RUSTC_WRAPPER` has no effect on GN.

The release workflows set `MACOS_COMPILER_CACHE: off`, and
`scripts/verify_macos_ci.py` requires it.

### Linux, static reading only

No Linux build ran.

- The four profiles under `config/profiles/` set `cc_wrapper = "/usr/bin/ccache"`,
  and `scripts/verify-gn-args.py` asserts it.
- The `Dockerfile` sets the `CCACHE_*` policy, with
  `CCACHE_COMPILERCHECK=content`. `config/inputs.lock` pins `ccache=4.13.6-r0`.
- Gate A, `scripts/verify-environment.py`, asserts the policy and a direct hit.
- Gate F, `scripts/audit-chrome-graph.py`, requires `/usr/bin/ccache` on every
  compile and forbids it on links.
- `scripts/build.py` records `ccache --show-stats` before and after a build.

### Controls

The controls build `base` and `third_party/boringssl`: 2,032 compiles.

The retained profile turns explicit Clang modules on, and neither cache handles
them. To measure caching at all, the arms below add `use_clang_modules=false`
and `enable_precompiled_headers=false` to every output directory. The second
argument is needed because GN turns PCH on once modules are off, and Chromium's
PCH step then fails to compile.

ccache is upstream 4.14.3, because `laputa-systems/ccache` publishes no release
([laputa-systems/ccache#6](https://github.com/laputa-systems/ccache/issues/6)).
sccache is not installed on this host and was not measured.

## KC2 and KC4: the owned pair and the GN selector

`MACOS_COMPILER_CACHE=kache` is described in the
[macOS guide](../../macos.md). `tests/test_macos_backend.py` covers acquisition
outside `fetch`, a pair from two releases, a missing executable, a corrupt
executable, a changed tool lock, ambient `KACHE_*` variables, and `auto` never
choosing Kache.

`fetch` installed the pinned pair and `configure` wrote its absolute path into
`cc_wrapper` (35,313 targets). Sealed compiles run under the unchanged
`(deny network*)` profile. They cannot reach a daemon, so Kache uses its local
engine.

## KC5: correctness and lifecycle

### Subgraph, modules off

`base` and `third_party/boringssl`, 2,032 compiles into an empty output
directory. "Warm" is a second empty output directory with the filled store.

| Arm | Wall | CPU user + system | Cache results |
| --- | --- | --- | --- |
| Cache off, cold | 218 s | 1,182 + 121 s | |
| ccache, cold | 267 s | 1,309 + 230 s | 2,032 misses |
| Pinned Kache, cold | 455 s | 1,120 + 157 s | 2,032 passthroughs |
| Fixed Kache, cold | 302 s | 1,390 + 281 s | 2,030 misses, 2 duplicates |
| ccache, warm | 36 s | 141 + 39 s | 1,908 direct hits, 124 misses |
| Fixed Kache, warm | 87 s | 361 + 154 s | 2,032 hits |

The fixed Kache cold and warm directories match the cache-off directory: 2,442
of 2,442 objects and 2,306 of 2,306 recorded dependency lists. The pinned
release refused `-gdwarf-aranges` on every compile, and
`-fvisibility-global-new-delete=force-hidden`, `-fno-objc-arc-exceptions` or
`-Wa,-fdebug-compilation-dir,.` on some. It also spawned a daemon that could not
start on each compile, with a median startup cost of 428 ms. A second build of an
up-to-date directory ran no compile under either cache (2.8 s and 2.9 s).

Every warm Kache hit ran the preprocessor (median key time 163 ms, restore 1 ms).
ccache answered 1,908 units from its manifest without one. That is the measured
reason for the warm gap (KACH-99).

The same step costs the cold build. Summed over the 2,032 cold compiles, Kache
spent 414 s deriving keys and 125 s storing, against 1,095 s in the compiler.
At six jobs that is about 90 s of wall time, close to the 84 s overhead.

### Modules on, retained profile

The retained profile, unchanged, building `third_party/boringssl`: 441
compiles, of which 318 use Clang modules and 123 are assembly.

| Arm | Wall | Cache results | Objects against cache off |
| --- | --- | --- | --- |
| Cache off | 15 s | | |
| ccache, cold | 16 s | 318 `could_not_use_modules`, 123 misses | 440 of 440 identical |
| Pinned Kache, cold | 108 s | 441 passthroughs | 316 differ; 1 dependency list differs |
| Fixed Kache, cold | 25 s | 318 passthroughs, 123 misses | 440 of 440 identical |
| Fixed Kache, warm | 16 s | 318 passthroughs, 123 hits | 440 of 440 identical |

The fixed build passes the module compiles through because of `-fmodules` and
its related flags (KACH-26). The pinned release also passes the 123 assembly
compiles through, for `-gdwarf-aranges` and `-Wa,-fdebug-compilation-dir,.`.

### Invalidation

`probes.py` compiles fixtures with the real command of
`obj/base/base/at_exit.o`. Each step compiles through the cache and with the
bare compiler into the same paths and compares object and depfile. All 18 steps
matched for fixed Kache and for ccache.

| Change | Fixed Kache |
| --- | --- |
| Same inputs again; define removed; header reverted; SDK header restored | hit |
| New define; header edit; response file added or edited | miss |
| SDK header edited; SDK cloned to another path | miss |
| Compiler cloned to another path; compiler bytes changed at the same version | miss |
| Compile error, twice | error both times, then a hit after the fix |
| Six identical compiles at once | 1 compiler run, 5 hits |

SDK and compiler paths are relative in these steps, as in Chromium's commands.
An absolute path on the command line is rewritten to a placeholder in debug
information, so such an object differs from an uncached one by design.
`KACHE_CC_PATH_NORMALIZE=0` avoids that and was rejected: it gave every output
directory its own keys, and 2,032 of 2,032 units recompiled.

### Lifecycle

`lifecycle.py` builds `third_party/boringssl` (440 compiles) with fixed Kache.
Every build succeeded, and every object and dependency list matched the
cache-off build.

| Scenario | Result |
| --- | --- |
| SIGINT, then SIGKILL, during a cold build | No process survived; the resumed build matched; a fresh directory then hit 440 of 440 |
| Two builds at once into one empty store | 440 misses and 440 hits: each unit compiled once |
| Every stored blob damaged | The next compile missed and repaired the entry, then hit |
| Store volume with 4 MiB free | 440 misses, build succeeded |
| Store volume with no usable space | 440 passthroughs (`store unavailable`), build succeeded |
| Store limit of 4 MiB, outputs built by misses | An automatic sweep evicted 58 entries and left 3.6 MiB; the rebuild hit 382, missed 58 and matched |

No Kache process from the tested build remained afterwards.

Kache keeps an entry whose removal would free no disk, and leaves it out of the
limit. On APFS a restored output is a clone of its stored blob. A second sweep,
over that rebuilt directory, evicted 20 entries, kept 253 (3.0 MiB) that
outputs still shared, and ended at 6.6 MiB against the 4 MiB limit. So
`local_max_size` bounds the blocks that only the store holds, not the size of the
store. The shared blocks cost no disk beyond the outputs.

### Relocated checkout and edits

An APFS clone of the source, tools and inputs at another path built the same
2,032 compiles with the stores filled from the original path.

| Arm | Wall | Cache results | Against the original uncached build |
| --- | --- | --- | --- |
| Cache off | 208 s | | 2,442 of 2,442 objects identical |
| ccache | 40 s | 1,908 direct hits, 124 misses | 2,442 of 2,442 objects identical |
| Fixed Kache | 98 s | 2,031 logged hits, no miss | 2,442 of 2,442 objects identical |

All 2,306 dependency lists matched too, so neither the objects nor the depfiles
of this subgraph depend on the checkout path.

`edits.py` then edited one file at a time in that copy, rebuilt, restored it and
rebuilt again. Each header edit adds a function that every including object
emits, so a stale object cannot compare equal.

| Edited file | Objects rebuilt | Fixed Kache: edit, revert | ccache: edit, revert |
| --- | --- | --- | --- |
| Source, `base/at_exit.cc` | 1 | miss, hit | miss, hit |
| Header, `base/at_exit.h` | 4 | 4 misses, 4 hits | 4 misses, 4 hits |
| Generated header, `debugging_buildflags.h` | 433 | 433 misses, 433 hits | 433 misses, 433 hits |

After every edit and revert, both caches' objects and dependency lists matched
the uncached arm.

The 433 generated-header misses took 388 s with Kache, 88 s with ccache and 63 s
uncached. macOS reported memory pressure, so Kache ran the compiles one at a
time: compiler time summed to 346 s and permit waits to 1,759 s.

## Kache defects

Each is fixed in its own pull request against `joshuarli/kache`, with a
regression test. None is merged or released. The compiler-content fix makes the
first compile against an empty store about 120 ms slower and leaves hit latency
unchanged; the pull request has the numbers.

| Defect in `release-d7e00e2c` | Effect here | Pull request |
| --- | --- | --- |
| A sandboxed client still starts a daemon | A doomed process and a warning on every compile | [#234](https://github.com/joshuarli/kache/pull/234) |
| Four Chromium flags are unclassified | Every compile passes through with modules off | [#236](https://github.com/joshuarli/kache/pull/236) |
| `-D__TIMESTAMP__=` still keys input mtimes | 1,170 of 2,032 units recompiled in a second output directory | [#237](https://github.com/joshuarli/kache/pull/237) |
| A relative compiler is launched by an absolute path | Objects and depfiles name the checkout | [#238](https://github.com/joshuarli/kache/pull/238) |
| The key ignores the compiler program's content | A compiler rebuilt at the same version reuses old objects | [#235](https://github.com/joshuarli/kache/pull/235) |

## Limits

- The measurements use an unreleased Kache build. They qualify the fixes, not a
  pinned tool.
- Clang modules stay uncached. Caching them needs explicit-module support in
  Kache (KACH-26) or a profile without modules, which is an owner decision.
- No full-browser build, staged product or browser acceptance ran.
- ccache passed the same invalidation probes; it did not run the lifecycle
  scenarios.
- Cache results come from each cache's own counters and event log. Kache's log
  lost one event in two runs (440 for 441 compiles, and 2,031 for 2,032); the
  objects of both runs matched.

## KC6 readiness

m1-max is not ready to run the KC6 matrix. No full build ran here.

| Blocker | Detail |
| --- | --- |
| No pinned release with the fixes | KC6 measures pinned Kache. Release the fixes, then update `.github/tools.lock.json` |
| Modules decision | With the retained profile no cache handles C++. Measuring needs `use_clang_modules=false` in every arm, plus an uncached modules-on baseline to show what that costs |
| Disk | 79 to 95 GiB free during this work. The full-build preflight needs 80 GiB, and this campaign keeps 60 GiB free, so two output directories cannot coexist |
| Shared host | Load ranged from 3 to 24. Kache also runs compiles one at a time while macOS reports memory pressure, and the host reported warning level. ccache does not, so record `permit_wait_ms` for every arm |

The one full-build measurement is the release job of 2026-12-12: 3 h 16 min,
uncached, on a 10-core M1 Max ([macOS guide](../../macos.md#release-runner)).
Three paired cold samples of three arms are nine such builds, about 30 hours,
before warm, relocated and incremental scenarios. Plan two to three days of a
quiet host with at least 150 GiB free.

When the blockers are cleared, one arm is:

```sh
export CHROMIUM_WORK_ROOT="$PWD/.work/macos-arm64"
D=docs/qualification/2026-12-14-kache-macos
MACOS_COMPILER_CACHE=kache ./chromium-build --platform macos --arch arm64 \
    --profile macos-release fetch
for arm in off ccache kache; do
    python3 -I $D/subgraph.py gen k6-$arm --cache $arm --store k6 \
        --arg use_clang_modules=false --arg enable_precompiled_headers=false
done
nice python3 -I $D/subgraph.py build k6-off --cache off --store k6 --jobs 6 chrome
nice python3 -I $D/subgraph.py build k6-kache --cache kache --store k6 --jobs 6 chrome
python3 -I $D/subgraph.py compare k6-off k6-kache
```

Run the ccache arm the same way. For a warm sample, generate a second output
directory with the same `--store` and build it.

## Rerun

From the repository root, with a configured work root:

```sh
export CHROMIUM_WORK_ROOT="$PWD/.work/macos-arm64"
D=docs/qualification/2026-12-14-kache-macos
python3 -I $D/subgraph.py gen q-off-1 --cache off \
    --arg use_clang_modules=false --arg enable_precompiled_headers=false
python3 -I $D/subgraph.py build q-off-1 --cache off base third_party/boringssl
python3 -I $D/probes.py q-off-1 --kache KACHE_BUILD_DIR
python3 -I $D/lifecycle.py q-off-1 --kache KACHE_BUILD_DIR
```

The relocated-checkout and edit runs need a clone of the work root and the same
Ninja targets built there; `edits.py` refuses the primary work root.

Each script's header gives its other arguments.
