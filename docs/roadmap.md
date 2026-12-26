# Roadmap

This is the single plan for this repository: all current and future work, and the handoff for resuming it. Campaigns are sections below, and their items interleave in **Sequence**. "Resume the roadmap" means continue from **Status**.

## Status

- **State:** static-musl Linux migration active under the
  [fleet requirement](https://github.com/laputa-systems/stuff/blob/main/docs/policy-development.md#static-musl-for-owned-linux-builds).
  The owner dropped the Fil-C Hydrogen feasibility campaign on 2026-11-24.
- **Checkpoint:** the Hydrogen amd64 r3 candidate passed
  [static setuid helper qualification](static-musl-linux.md#hydrogen-amd64-setuid-helper-checkpoint)
  against r2, including runtime RELRO and both sandbox modes. The browser
  and Crashpad handler retain their r2 dynamic executables. CHB-37 tracks
  removing the handler.
- **Owner direction, 2026-12-14:** [Kache across the Chromium build](#campaign-kache-across-the-chromium-build) is a separate build-infrastructure campaign that preserves native-host and product holds. KC1, KC2, KC4 and macOS KC5 are qualified on the released pair `release-7ba33eb6` ([released-pair record](qualification/2026-12-15-kache-macos-released-pair/README.md)): the modules-off subgraph and retained-profile `third_party/boringssl` match cache off with identical objects and dependency lists. KC6 full-build performance remains open on a quiet host with at least 150 GiB free.
- **Workstation browser, 2026-12-23:** the owner approved a second Hydrogen
  desktop, [`chromium-desktop-release`](linux.md#workstation-profile), for
  Laputa Workstation. The amd64 r3
  archive passes the browser qualification with its added input, ALSA, PDF,
  DevTools and net-log checks. It ships 21 shared libraries; Hydrogen r3
  ships 69. r1 and r2 were not published. r1
  started a hidden renderer for the address bar, parsed its filter lists in
  every new profile, and shipped its symbols. r2 held no licence texts. r3
  adds [the texts, a source statement, an SBOM and a source
  archive](linux.md#licences-and-source) and leaves out seven filter lists
  over their terms. Only `chrome` differs from r2 among the ELF files,
  because the list table is compiled into it. r3 is published with its source
  archive, and Laputa installs it (laputa#126). The appliance archive still
  carries neither texts nor the list policy. CHB-41 tracks the missing file chooser.
- **Helium retired, 2026-12-23:** the repository builds only the `chromium`
  product. Published Helium archives and tags stay. The desktops' prepared
  source trees did not change with the removal.
- **Chromium 159 paused, 2026-12-23:** the source is ported and passes gates
  A to F for `chromium-desktop-release` on amd64. The full build is stopped
  part-way to free the shared host; nothing is packaged or accepted. Resume
  just before the Workstation install gate, or earlier if the owner asks:
  [resume the Chromium 159 build](#resume-the-chromium-159-build).
- **Next:** CHB-42 when its resume condition is met. Until then resolve the [static browser startup constraint](static-musl-linux.md#static-browser-startup-constraint)
  in CHB-40 and qualify the browser's graphics and NSS paths with its
  existing process isolation. The arm64 helper build and qualification
  remain open.

## Resume the Chromium 159 build

The build stopped on 2026-12-23 at 21:27 UTC, interrupted cleanly. Its last run
reached step 11,399 of 34,307, on top of about 21,800 steps from earlier runs.
Ninja continues from the finished objects in two Docker volumes on threadripper.
Keep both:

- `ungoogled-chromium-159-desktop-work-amd64`: sources, inputs and build output
- `ungoogled-chromium-159-ccache-amd64`: compiler cache

The builder image is `ungoogled-chromium-desktop-builder:159.0.8154.112-amd64`.

One compile failed and is redone on resume: `core_hot/element.o`, from Blink's
`element.cc`. The container reached its 8 GiB limit and the kernel killed that
compiler. The same command passed when run alone, so the source is fine.

Resume from a checkout of `feat/chromium-159`, or of the branch it merged into:

```sh
CHROMIUM_CONTAINER_LIMITS='--memory 14g --memory-swap 14g --cpuset-cpus 8-15 --cpu-shares 128' \
  agent-admit --class bench --name chb42-build --memory-max 14G --wait 20m -- \
  nice -n 10 ./chromium-build --profile chromium-desktop-release --arch amd64 --jobs 7 build
```

This includes the final `chrome` link. Exit 75 means the host has no room yet;
run it again. Expect at least three more hours.

- **Memory:** 8 GiB is too little for seven jobs. The container kept reaching
  its limit, dropped its file cache and read its sources again: 108 GB read and
  84 GB written in 84 minutes. Use more memory, or fewer jobs if 14 GiB does
  not fit.
- **Links:** `--thinlto-jobs=all` follows the CPU set, so keep
  `--cpuset-cpus`. With 32 threads the `mksnapshot` link was killed at
  5 GiB; with 8 threads it passed at 8 GiB. The final link has not run yet, so
  its memory need is unknown.
- **After the build:** run `image` and the gates again before packaging,
  because the notices scripts changed after this image was built. Then follow
  [Build and acceptance](linux.md#build-and-acceptance) and the
  [workstation profile](linux.md#workstation-profile). The Wayland product's
  source preparation is also still open.

## Campaign: Kache across the Chromium build

**Owner direction, 2026-12-14:** make the owned
[joshuarli/kache](https://github.com/joshuarli/kache) fork the qualified compiler
cache for Chromium on both supported native build backends. Chromium is the
large C/C++ canary for a cache that must remain useful across Rust, C/C++ and
different build systems. Demonstrate real build-time and disk benefits, not
merely a functioning wrapper or a high synthetic hit rate.

### Status and scope

- **Landed (2026-12-14, macOS):** the KC1 macOS inventory and a static reading
  of the Linux one, `MACOS_COMPILER_CACHE=kache` with the owned pair (KC2,
  KC4), and KC5 on `base` and `third_party/boringssl`. The
  [qualification record](qualification/2026-12-14-kache-macos/README.md) holds
  the evidence.
- **Landed (2026-12-15, macOS):** KC5 reran on the pinned released pair
  `release-7ba33eb6` (Kache pull requests 234–238). Cold and warm modules-off
  `base` and `third_party/boringssl` subgraphs, and the retained profile's
  non-module compiles, match cache off with identical objects and dependency
  lists ([released-pair record](qualification/2026-12-15-kache-macos-released-pair/README.md)).
  The earlier `release-d7e00e2c` changed objects and passed C++ through.
  With Clang modules on, as the retained profile has them, no cache handles C++.
  A warm Kache rebuild took 87 s against 36 s for ccache.
- **Decided (2026-12-14):** KC6 benchmarks every arm with a modules-off profile
  (`use_clang_modules=false`, which also needs
  `enable_precompiled_headers=false`), because ccache cannot use Clang modules
  either. The retained production profile is unchanged. Explicit module support
  in Kache is its own ticket there, KACH-101.
- **Next:** KC6 on a quiet macOS host with at least 150 GiB free.
- **Held:** KC3 (Linux GN integration) is skipped for now by owner direction.
- This is build infrastructure, not a resumption of paused Hydrogen, bctl,
  Reactor or Manganese product work. Preserve the existing static-musl acceptance
  sequence and host holds. Schedule heavy runs only on an available authorized
  native host without disturbing existing builds.
- Baseline: Linux GN uses `/usr/bin/ccache` for compile commands; Gate A checks
  direct cache reuse and Gate F independently audits the target graph.
  macOS selects `off|ccache|sccache|kache|auto` in `scripts/macos_backend.py`;
  release and smoke policies deliberately disable compiler caching. The
  Shadowdriver Rust acceptance wrapper does not prove Chromium uses Kache.
  The current buildlib tool lock pins CPython only. Stuff's stack map records
  the missing Chromium-build Kache selection canary.
- Targets: x86_64 Linux musl and native Apple Silicon macOS Chromium. Do not
  expand Linux architecture scope. Historical arm64
  Linux work does not qualify a new supported target. Use the retained
  Chromium profiles and their actual locked toolchains and PGO/ThinLTO
  settings where applicable.
- Kache owns compiler caching, storage, coalescing and correctness; GN/Ninja
  retain build-graph ownership. Keep compiler, linker, SDK, source, patches
  and product behavior fixed for comparisons. No new cache engine, Cargo
  replacement, compiler upgrade or relaxation of product acceptance.
- Fix producer defects in Kache with narrow reproductions and regression
  tests, not consumer-only permanent workarounds. Its C/C++ parity oracle
  and MBX campaign are relevant but do not substitute for Chromium evidence.

### Sequence

| Slice | Depends on | Deliverable and acceptance |
| --- | --- | --- |
| KC1 — inventory and baseline | none | Enumerate actual GN/Ninja C/C++, Rust, generator and link edges per retained profile, cache selectors, Gate A/F, phase reports and release verifier. Pin Chromium inputs and compiler identity. Establish uncached and existing ccache controls; include sccache on macOS if relevant. |
| KC2 — acquire owned Kache | KC1 | Use the fleet-approved buildlib/owned-tool lock mechanism to acquire frontend and engine from one owned release, verify asset digests and executable identity, and record both in phase evidence. Linux tools meet static-musl provenance and run inside the builder; macOS tools are arm64. No ambient PATH fallback, host install, home sync or network fetch in sealed phases. Exercise missing, corrupt and mismatched pair failures. |
| KC3 — Linux GN integration | KC2 | Route eligible Clang C/C++ compile edges through pinned Kache, not nested ccache. Preserve explicit compiler/sysroot selection, response files, Ninja depfiles and link edges. Adapt Gate A to demonstrate real misses then hits and Gate F's independent oracle to verify the actual selected wrapper and unchanged target/link commands. Keep off and legacy comparators during qualification. |
| KC4 — macOS GN integration | KC2 | Add explicit Kache selection with fail-closed provisioning; report pinned path, version, engine and store. Preserve work-root ownership, sealed network contract, SDK/Metal/toolchain identity and staged signing. Prove local engine startup and IPC under existing sandbox rules; no ambient daemon or sandbox bypass. Verify generated commands. Linux need not wait for macOS. |
| KC5 — correctness and lifecycle | KC3 or KC4 per target | Focused controller fixtures and real Ninja subgraphs precede whole-browser builds. Exercise header/generated-header edits, defines, response files, toolchain/sysroot/SDK changes, source relocation, depfile restoration, debug/path metadata, PCH/modules and auxiliary outputs actually present. Prove misses after changed inputs, hits after identical inputs, clean equivalence, concurrent coalescing, cancellation/restart, disk pressure and bounded eviction. Classify unsupported commands as passthrough. Direct GN rustc wrapping is eligible only if supported and proven; Cargo RUSTC_WRAPPER alone is not proof for GN. |
| KC6 — real Chromium performance and product proof | KC5 per target | Execute the native benchmark matrix below, then stage/package and exercise actual retained-product acceptance on cached and uncached builds. Keep digest-bound evidence under docs/qualification/ with large traces in retained artifacts. A microbenchmark or small target is not a substitute for full Chromium. |
| KC7 — default and release integration | KC6 per target | Make owned Kache the normal local compiler-cache choice independently on each qualified backend; retain explicit off as oracle and recovery path. Retire legacy production selectors only after parity and performance proof; preserve reference benchmark access. Reconcile AGENTS, platform guides, phase reports, Gate A/F and Stuff's Kache consumer canary. Qualify the release-runner path separately before replacing its deliberate cache-disabled policy. |

### Benchmark and correctness contract

Use identical locked source, compiler, GN args, SDK/sysroot, Ninja target,
jobs, machine and storage for cache off, existing ccache (and relevant macOS
sccache control), and pinned owned Kache. Run the full retained Chromium
build on each supported backend, with representative Ninja subgraphs for
rapid iteration. Measure cold store cost, warm fresh output directory,
relocated checkout, no-op, leaf C++ edit, shared/generated-header edit,
branch or patch transition and return, and overlapping concurrent build
subgraphs or worktrees under a fixed CPU budget. Do not confuse a Ninja
no-op with a compiler-cache hit. Inspect Rust/Crubit compile edges actually
present and classify intentionally uncached edges. Direct linker invocations
and generators are not presumed cacheable.

Record configure/build wall time separately from provisioning, fetch and
package; compiler/link time, CPU, peak RSS, aggregate throughput, eligible
calls/hits/misses/passthroughs and reasons, store size, allocated disk blocks
(including APFS/XFS shared blocks where applicable), bytes read/written and
restore overhead. Preserve raw samples, commands, machine/filesystem and
exact source/tool/cache identities. Repeat bounded scenarios at least three
paired times, alternate arm order, report median and spread; budget full
builds explicitly and disclose limited samples. Preserve resumable state,
avoid competing workloads and check free space; CHB-38 remains relevant.

Provisional promotion targets (confirm before measurements, not after):
at least 90% hits among eligible repeated identical compile actions on a
fresh output tree; cold overhead at most 10% versus cache off and no material
no-op regression; at least 20% lower full warm rebuild wall time versus
cache off and noninferiority to ccache (within 5% median), with a demonstrated
storage or throughput advantage over the legacy cache. Report whole-graph
coverage as well as eligible hit rate. If a target is missed, profile and fix
the measured bottleneck in Kache or retain a scoped fallback pending owner
review; never redefine the baseline or omit losing workloads.

Correctness is a hard gate: compare objects and required sidecars against
clean compiler outputs when deterministic, and use documented normalized or
semantic comparison where genuine nondeterminism is demonstrated. Verify
invalidation and negative controls, final product identity and behavior.
Retain existing source/signature, sandbox, graphics, NSS, packaging,
static-musl and browser acceptance gates; cached builds cannot bypass them.
On macOS retain staged codesign verification and native browser acceptance,
including headed/headless Metal where required. Do not claim static Linux
qualification from a historically dynamic control; record the exact product
checkpoint and keep outstanding static gates open.

### Cache trust and release policy

Use isolated, bounded stores and task-owned engine/config/socket paths;
avoid ambient configuration, nested wrappers and global daemon reuse.
If sharing a store across checkouts, prove isolation, path identity,
concurrency and cleanup; writable build trees remain private. No remote
service or cross-trust cache reuse by default. Preserve sealed build phases
and runner credential isolation. The public repository's JIT macOS runner
remains ephemeral. A reusable release store must have an explicit approved
ownership/lifetime/disk/trust policy and never accept untrusted PR writes.
Do not silently make release builds depend on prior writable cache state.
Retain a cold uncached release verification path and exact provenance.
Until this proof and release-policy review pass, the current cache-off
release workflow remains the control; do not dispatch a release as part of
this campaign.

Completion requires native integration and reproducible correctness and
performance evidence for both supported backends, without hidden fallback.
A blocked native host is a pending gate, not acceptance.

## Later

Every open ticket in [TODO.md](../TODO.md), in priority order (`todo list`).
