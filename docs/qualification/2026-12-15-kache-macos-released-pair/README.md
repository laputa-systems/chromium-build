# Kache released pair on macOS arm64, 2026-12-15

Rerun of the KC5 subgraph arms from
[the 2026-12-14 record](../2026-12-14-kache-macos/README.md) on the released
Kache pair `joshuarli/kache`
`release-7ba33eb6b1e0514e28e429fe9593d8cc501fdac1` (`.github/tools.lock.json`).
These are released-pair results: the lock pins that release through
`buildlib tools lock`, the macOS asset digests were verified against the
release's `SHA256SUMS`, and `subgraph.py provision` installed both executables
and wrote `metadata/kache-macos.json`.

Host: Apple M1 Max, 10 cores, 64 GiB, macOS 27.2.1, APFS. The host was shared
and heavily loaded during the runs (load averages 10 to 54), so every timing
below is one sample on a shared host and is not comparable with the quieter
2026-12-14 run. The object counts and cache counters are the evidence.

## Inputs and tools

- Chromium 156.0.8078.47, the bundled clang 24.0.0git at
  `86922d51225db089fffb99475eefc4904f79e3c8`, profile `macos-release`, Ninja
  `-j6`.
- Kache frontend `kache` sha256
  `c4e09a7caf29050e3dc521014a1832ca9e08cd080cbd916404b8c9cecce0dc30` and
  engine `kache-engine` sha256
  `c3fd0d7b04ff82b0379b72dc13c670817b59a2866901e16a4b4eef348cb6f7b8`,
  both reporting `kache 2.0.0-rc.2`.

## Subgraph, modules off

`base` and `third_party/boringssl`, 2,032 compiles into an empty output
directory, with `use_clang_modules=false` and `enable_precompiled_headers=false`.
Cold used an empty store; warm used a second empty output directory with that
store filled.

| Arm | Wall | CPU user + system | Load start to end | Cache results |
| --- | --- | --- | --- | --- |
| Cache off | 328.8 s | 1,420.8 + 223.5 s | 9.8 to 27.4 | |
| Released Kache, cold | 1,206.8 s | 1,597.9 + 644.6 s | 25.4 to 54.3 | 2,030 misses, 2 duplicates, 0 passthroughs |
| Released Kache, warm | 248.6 s | 518.1 + 225.4 s | 42.9 to 52.1 | 2,032 hits, 0 passthroughs |

Median Kache startup was 1 ms and there were no daemon handoff warnings.

Objects and recorded dependency lists against the cache-off directory:

| Output | Objects identical | Dependency lists identical |
| --- | --- | --- |
| Cold | 2,442 of 2,442 | 2,306 of 2,306 |
| Warm | 2,442 of 2,442 | 2,306 of 2,306 |
| Cold against warm | 2,442 of 2,442 | 2,306 of 2,306 |

The release refuses the same two duplicate units on the cold arm as the fixed
build did, and restores every object and dependency list identically.

## Retained profile, modules on

`third_party/boringssl` with the unchanged `macos-release` profile: 441
compiles, of which 318 use Clang modules and 123 are assembly. Cold and warm
each used a fresh store and output directory, warm after cold.

| Arm | Wall | CPU user + system | Cache results | Objects against cache off | Dependency lists against cache off |
| --- | --- | --- | --- | --- | --- |
| Cache off | 24.1 s | 58.3 + 18.7 s | | | |
| Released Kache, cold | 28.8 s | 61.5 + 22.2 s | 318 passthroughs, 123 misses | 440 of 440 identical | 441 of 441 identical |
| Released Kache, warm | 25.0 s | 59.7 + 20.5 s | 318 passthroughs, 123 hits | 440 of 440 identical | 441 of 441 identical |

The 318 module compiles pass through with `cc modules — not yet` and the
`-fmodules` family of flags; the 123 assembly compiles now cache and hit. No
daemon handoff warnings occurred and median startup was 1 ms.

## Commands

From the repository root with `CHROMIUM_WORK_ROOT="$PWD/.work/macos-arm64"`:

```sh
D=docs/qualification/2026-12-14-kache-macos
python3 -I $D/subgraph.py provision
python3 -I $D/subgraph.py gen kc5p-off --cache off \
    --arg use_clang_modules=false --arg enable_precompiled_headers=false
python3 -I $D/subgraph.py gen kc5p-cold --cache kache --store kc5pinned \
    --arg use_clang_modules=false --arg enable_precompiled_headers=false
python3 -I $D/subgraph.py gen kc5p-warm --cache kache --store kc5pinned \
    --arg use_clang_modules=false --arg enable_precompiled_headers=false
nice python3 -I $D/subgraph.py build kc5p-off --cache off base third_party/boringssl --jobs 6
nice python3 -I $D/subgraph.py build kc5p-cold --cache kache --store kc5pinned base third_party/boringssl --jobs 6
nice python3 -I $D/subgraph.py build kc5p-warm --cache kache --store kc5pinned base third_party/boringssl --jobs 6
python3 -I $D/subgraph.py compare kc5p-off kc5p-cold
python3 -I $D/subgraph.py compare kc5p-off kc5p-warm

python3 -I $D/subgraph.py gen kc5p-mod-off --cache off
python3 -I $D/subgraph.py gen kc5p-mod-cold --cache kache --store kc5pmod
python3 -I $D/subgraph.py gen kc5p-mod-warm --cache kache --store kc5pmod
nice python3 -I $D/subgraph.py build kc5p-mod-off --cache off third_party/boringssl --jobs 6
nice python3 -I $D/subgraph.py build kc5p-mod-cold --cache kache --store kc5pmod third_party/boringssl --jobs 6
nice python3 -I $D/subgraph.py build kc5p-mod-warm --cache kache --store kc5pmod third_party/boringssl --jobs 6
python3 -I $D/subgraph.py compare kc5p-mod-off kc5p-mod-cold
python3 -I $D/subgraph.py compare kc5p-mod-off kc5p-mod-warm
```

## Limits

- These qualify the pinned released pair on the two KC5 subgraphs only. No
  full Chromium build, staged product or browser acceptance ran (KC6).
- Clang modules still pass through and stay uncached (KACH-101); the retained
  profile caches only its non-module compiles.
- Each arm is one sample on a shared, heavily loaded host. The timings do not
  establish a performance ratio; they only show the arms ran and matched.
- Invalidation probes and lifecycle scenarios were not rerun on the released
  pair.
