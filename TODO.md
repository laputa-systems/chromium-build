Prefix: CHB
Next: 43

### CHB-11 · P1 · bound back-to-back begin frames sent to the browser UI compositor in unthrottled headless

- **Area:** Performance
- **Where:** `components/viz/common/frame_sinks/begin_frame_source.cc` (`BackToBackBeginFrameSource::DidFinishFrame`, `OnTimerTick`), `cc/scheduler/scheduler.cc` (frames skipped with `kRecoverLatency`), `config/patches/bounded-back-to-back-begin-frames.patch` (in `scripts/prepare-source-driver.py` `DESKTOP_PATCHES`), the related Helium patches in `config/patches/helium/` and `config/helium.patch-disposition.json`, and `docs/chb11-linux-candidate.md`; consumer evidence in laputa-systems/bctl `tests/bench/results/2026-11-15-ui-begin-frame-flood/` and the switch list in bctl `guest/appliance/src/browser.rs`
- **Problem:** bctl's appliance browser (Hydrogen, the `chromium-wayland-release` desktop, formerly Helium) runs headless with `--disable-frame-rate-limit`, which makes Viz use `BackToBackBeginFrameSource`. That source re-ticks as soon as every observer finishes a frame. During each navigation and click, the browser process's own `ui::Compositor` on Linux Aura/Ozone needs a main frame while an earlier frame awaits acknowledgement, so its cc scheduler drops every begin frame with `kRecoverLatency` and the next arrives at once. In five warm open-and-click cycles of the Speedometer news fixture, the browser main thread receives 10k–28k `viz.mojom.CompositorFrameSinkClient` messages and 10k–13k `DidNotProduceFrame` events, against about 200 messages for native macOS Chromium, which composites its UI through Cocoa. Renderer main-thread task time is at parity, yet guest news open and click are 39.4/22.0 ms against 22.4/12.6 ms for native Helium, on a two-vCPU VM where this spin competes with the renderer. Kiosk mode removes browser UI paints but not the flood, and no switch or feature bounds the source. That the flood causes the latency gap is unproven; it is consistent with warm news falling from 388.9 to 245.9 to 204.9 ms at one, two and four vCPUs. The 1 ms bound in `1a71f38` is now in the Chromium desktop series (`fe2308d`). `docs/chb11-linux-candidate.md` records its Linux candidate A/B: browser-main `CompositorFrameSinkClient` messages fell from 5,137 to 165 and `DidNotProduceFrame` from 5,127 to 66, and live CPU dropped, but screenshot response rose from 34.42 to 37.24 ms and the combined operation distributions overlap, so no overall latency win is established and the ticket remains open.
- **Recommendation:** Keep the 1 ms bound and the unthrottled screenshot/input path, which Hydrogen now carries. Finish the open acceptance from `docs/chb11-linux-candidate.md`: an isolated comparison baseline, the macOS/HVF workflow comparison, a screenshot-regression check and wider browser qualification, and confirm the bound does not regress fresh-frame latency.
- **Fix with:** make-it-fast
- **Effort:** L

### CHB-21 · P1 · Replace the Helium build with ungoogled Chromium for Wayland on arm64 and amd64

- **Area:** Build
- **Where:** config/inputs.lock (Chromium 156.0.8078.79, `package_revision` 3), config/helium.inputs.lock (Helium 0.20.3.1, Chromium 156.0.8078.79), config/patches/helium/, scripts/linux_product.py PRODUCTS and PROFILES, scripts/prepare-helium.py, config/profiles/helium-wayland-release.gn, config/profiles/chromium-wayland-release.gn
- **Problem:** Two browser lines still ship from this repository. The chromium product now pins Chromium 156.0.8078.79 and builds the lean chromium-wayland-release desktop for linux/amd64 and linux/arm64 (`fe2308d`, #29) and the chromium-desktop-release workstation desktop for linux/amd64, and bctl promoted Hydrogen (BCTL-59); the helium product, locks, patches and docs remain. Most of Helium (256 of 346 patches) is branding, UI, settings, services and features that bctl disables or that local patches undo, and its rounded contents cost bctl a render pass per headed frame (bctl BCTL-48). The owner accepted retiring the Helium build on 2026-11-19 and made it the browser-build priority.
- **Recommendation:** Follow docs/rfc/CHB-21-chromium-replaces-helium.md. The Chromium 156 pin, chromium-wayland-release profile, arm64 builder, adblock-rust series, begin-frame fix and musl patches are carried, and Hydrogen is qualified and promoted in bctl (BCTL-59); Laputa moved from the Helium package to the workstation archive in laputa#126, so no consumer builds on Helium any more. Remaining is the retirement: remove the helium product, `config/helium.*`, `config/patches/helium/`, `scripts/prepare-helium.py`, `scripts/setup-helium-adblock.py` (or first collapse the two `setup-*-adblock.py` scripts into one filters-parametrised module with `prepare-source.py`, `prepare-helium.py` and `macos_helium.py` passing tests), the Helium test scripts, Helium's Makefile/CI branches, cache volumes and builder image, and the Helium docs; then re-target or close CHB-8, CHB-9 and CHB-20.
- **Fix with:** none
- **Effort:** L
- **Design:** docs/rfc/CHB-21-chromium-replaces-helium.md

### CHB-42 · P1 · the shipped browser is three Chromium milestones behind and nothing notices

- **Area:** Security
- **Where:** `config/inputs.lock` and `config/macos.inputs.lock` (Chromium 156.0.8078.79 and 156.0.8078.47), `config/patches/`, consumers `packages/chromium/PKGBUILD.xsh` in laputa and the browser pin in bctl
- **Problem:** On 2026-12-23 Chromium's stable channel for Linux was 159.0.8154.112 (2026-12-17) and ungoogled-chromium had tagged 159.0.8154.112-1, while every archive here is 156. The Laputa Workstation is meant for daily browsing, so its browser lacks the security fixes of three milestones. No check compares the pin with upstream, and moving it is a manual port with no recorded cost.
- **Recommendation:** After CHB-21 has removed the Helium patches, move the workstation and wayland products to the newest ungoogled-chromium tag, and record in the pull request which local patches needed work and how long the port and build took. Drop or upstream patches that make each move expensive. Then add a read-only check of the pin against the stable channel that fails when a newer stable release is more than 14 days old, run where the fleet already runs scheduled checks. The Workstation install gate should require that check to pass.
- **Fix with:** none
- **Effort:** L

### CHB-8 · P2 · complete the Helium behavior acceptance matrix

- **Area:** Tests
- **Where:** `scripts/helium_test_fast.py` (`--product helium|chromium`), `scripts/test-functional.py`, `scripts/qualify-package.py`, `docs/helium-acceptance.md`
- **Problem:** Helium package acceptance now checks product identity, the Wayland window, page rendering, renderer sandboxing, clean shutdown, the package-revision-2 headless checks (headless-devtools, headless-identity, headless-page, headless-sandbox-renderer, headless-clean-exit, host-headless-load) and the revision-3 arm64 purity gate; `test-fast` also takes `--product chromium` for Hydrogen. The remaining rows in `docs/helium-acceptance.md` are still unexecuted by the package path: navigation and vertical tabs, settings, onboarding, privacy defaults, the bundled-uBlock/native-adblock counterpart, extension loading, download/upload, profile restart, native keyboard and clipboard, fonts, hardware graphics, media, TLS trust, and non-renderer sandbox observations. The Chromium functional harness covers several of these but has no Helium package path.
- **Recommendation:** Extend the harness with the remaining rows from `docs/helium-acceptance.md`, reusing the Chromium fixture and CDP transport where it fits and the compositor input path for keyboard and clipboard. Keep the negative controls, reject certificate and sandbox bypasses, and bind each result to the archive digest. Add the rows to `scripts/qualify-package.py` only when they actually pass. When CHB-21 removes Helium, retarget the matrix and harness to the Hydrogen `chromium-wayland-release` desktop.
- **Fix with:** none
- **Effort:** L

### CHB-9 · P2 · forward-port Helium's native adblock-rust experiment

- **Area:** Build
- **Where:** `docs/helium-adblock-rust.md`, `scripts/prepare-helium.py`, `scripts/setup-helium-adblock.py`, `config/helium.inputs.lock`, `config/patches/helium/adblock-*.patch`, `config/profiles/helium-wayland-release.gn`, `config/profiles/chromium-wayland-release.gn`, `config/profiles/macos-helium-release.gn`; upstream `imputnet/helium` branch `adblock-rust` (`88f7dda1`)
- **Problem:** The native adblock-rust forward-port is no longer experimental or off by default: package revision 9 (`6dd2a32`, `586ceef`) sets `enable_native_adblock = true` and defaults `helium.adblock.enabled` to true in the Helium and Chromium Wayland profiles and the macOS Helium profile, and `native-adblock-replaces-ublock.patch` stops loading bundled uBlock Origin. The Linux amd64 and arm64 r9 archives qualified with native adblock, the macOS Helium candidate blocks by default, and the crates and `helium-filters` ship from `fetch` with lockfile checksums. Still open: the remaining ~6% Speedometer cost against no blocker (most likely the per-request async engine hop), ~170 MiB of VM memory for the engine, `about:blank`/`data:` documents unfiltered, missing tests (frames and workers, redirects, scriptlets, cosmetic), WebTransport, and CNAME uncloaking.
- **Recommendation:** Keep the r9 default and finish the remaining gap: add the missing tests, decide WebTransport and CNAME uncloaking, filter `about:blank`/`data:` documents, and measure and close the ~6% Speedometer and ~170 MiB engine costs. Update `docs/helium-adblock-rust.md` and the package qualification once measured. When CHB-21 retires Helium, keep the Chromium desktop series and rename the pref to a product-neutral name.
- **Fix with:** none
- **Effort:** L

### CHB-16 · P2 · make HarfRust Hydrogen's shaper, then remove HarfBuzz

- **Area:** Build
- **Where:** config/patches/ (chromium product, `desktop-harfrust-shaping-default.patch` in `scripts/prepare-source-driver.py` `DESKTOP_PATCHES`), config/inputs.lock (`package_revision` 3; r2 shipped the default), config/packages.amd64.lock, config/packages.wayland.arm64.lock, config/system-library-preflight.schema.json; Chromium third_party/blink/renderer/platform/fonts/shaping/ and third_party/harfbuzz-ng/; consumer qualification in laputa-systems/bctl
- **Problem:** The owner decided on 2026-11-20 to adopt HarfRust. Hydrogen (Chromium 156) already compiles HarfRust and carries the `HarfRustShaping` feature. bctl qualified it against HarfBuzz on the packaged Hydrogen 156 arm64 binary (bctl 05419b49): 20 complex-script, emoji, OpenType-feature, variable-font and real-page fixtures rendered with 0 differing pixels and 0 line-width change, and a broken-layout control font proved the switch took effect. `desktop-harfrust-shaping-default.patch` (#37) makes `HarfRustShaping` stable for the desktop product, and package revision 2 (`10b7bec`) ships it by default; revision 3 keeps the r2 browser (`docs/static-musl-linux.md`). HarfBuzz stays compiled and required by its other callers.
- **Recommendation:** Confirm in bctl on the packaged r2/r3 default that it shapes with HarfRust (the broken-layout control font differs from a `--disable-features=HarfRustShaping` run). Then audit the remaining HarfBuzz callers and fallback shaping paths and remove HarfBuzz compilation and dependencies only when replacement coverage is proven. Enabling the feature is not eliminating HarfBuzz. Preserve the sandbox and browser acceptance gates.
- **Fix with:** `reference-parity`
- **Effort:** L

### CHB-40 · P2 · make Chromium's close interposer work in static Linux executables

- **Area:** Linux · static linkage
- **Where:** Chromium 156.0.8078.79 `base/files/scoped_file_linux.cc`; PR #60's `config/patches/musl-base-linker-wrap-close.patch`, `tools/hermetic_smoke/scoped_fd_link_smoke.cc` and `config/profiles/headless-static.gn`; `docs/static-musl-linux.md`, Static browser startup constraint
- **Problem:** The close() interposer resolves the underlying libc call with dlsym(RTLD_NEXT, "close"). Static musl returns NULL. Linking Chromium's //base into a static executable can terminate it at startup with status 133 and close symbol missing, as observed with the experimental static Crashpad handler. PR #60 (`7d6818f`, open) implements LLD `--wrap=close` with `__wrap_close`/`__real_close` behind `USE_LINKER_WRAPPED_CLOSE` in the static headless profile while keeping the dynamic dlsym path. Its Threadripper //base probe passed static link and raw close/ScopedFD destruction and terminated with 134 on closing an owned descriptor; a linked dynamic ownership run is still pending.
- **Recommendation:** Review and land PR #60's static-aware linker-wrapped implementation that preserves Chromium's descriptor ownership checks, finish the dynamic-control ownership run, keep the pinned //base static startup regression, then exercise the static browser's real startup and sandbox.
- **Fix with:** none
- **Effort:** M

### CHB-41 · P2 · the workstation browser cannot open a file chooser

- **Area:** Browser · Linux desktop
- **Where:** Chromium 156.0.8078.79 `ui/shell_dialogs/shell_dialog_linux.cc` (`CreateSelectFileDialog`), `chrome/browser/file_select_helper.cc`, `chrome/browser/download/download_file_picker.cc`; config/profiles/chromium-desktop-release.gn; config/patches/desktop-no-dbus.patch
- **Problem:** With GTK, Qt and D-Bus off, `CreateSelectFileDialog` returns null. Clicking a page's file input does nothing, and Save As cancels. Downloads to the default directory still work. The interim Helium package has the same gap (`use_dbus=false`, `use_gtk=false`), so the workstation profile does not regress it, but an everyday browser needs uploads.
- **Recommendation:** Pick one of two and qualify it with compositor input in `scripts/desktop_checks.py`: a small Views dialog inside the browser, which adds no library, or a helper program the browser starts, as `platform_util_linux_no_dbus.cc` does for `xdg-open`. The XDG portal needs D-Bus (`libdbus`, 297 KB) and a session bus.
- **Fix with:** none
- **Effort:** M

### CHB-18 · P3 · qualify browser payload reductions against required appliance capabilities

- **Area:** Build
- **Where:** scripts/stage-runtime.py; scripts/package-runtime.py; config/profiles/chromium-wayland-release.gn (and Helium GN profiles while retained); bctl BCTL-32 release census
- **Problem:** The Hydrogen chromium-wayland-release profile now builds with printing, PDF, ALSA, VA-API, Screen AI, background mode, native notifications and the DevTools frontend disabled (`fe2308d`; `docs/linux.md`). The workstation profile, `chromium-desktop-release`, also drops GLib, ATK, the Vulkan validation layers and bundled Mesa; the appliance keeps all of them. ANGLE's mock Vulkan driver (`libVkICD_mock_icd.so`, 0.7 MB) and the `pyproto` Python files are test inputs that both archives still ship. `stage-runtime.py` keeps only `en-US.pak` for the chromium desktop. SwiftShader/graphics libraries and the bundled Noto fonts in `scripts/package-runtime.py` remain; Helium's profiles still keep broad locales until retirement. Runtime-disable flags do not prove their code or files are unused, and current size/load contributions and feature requirements are not fully qualified. Crashpad is out of scope by owner decision and has its own ticket (CHB-37).
- **Recommendation:** Use a fresh digest-bound image size/runtime-load census to select one cut at a time. Start from the lean Hydrogen profile and separate graphics-library loading/web-feature coverage from fonts and locales, preserving multilingual shaping/fallback/screenshot behavior when considering font or locale changes. Keep required licenses and provenance. Do not remove components solely because a launcher flag disables behavior.
- **Fix with:** `blast-radius`
- **Effort:** L

### CHB-20 · P3 · native adblock refreshes its filter catalog from Helium's services at startup

- **Area:** Helium
- **Where:** components/helium_adblock/core/helium_adblock_service_refresh.cc (adblock-service-refresh.patch); components/helium_services/helium_services_helpers.cc GetUBlockAssetsURL; config/patches/adblock-offline-desktop.patch (Chromium desktop)
- **Problem:** With default prefs, a fresh profile of the macOS Helium candidate fetches https://services.helium.imput.net/ubo/assets.json soon after launch (seen in a net log). The filter refresh calls GetUBlockAssetsURL whenever kHeliumServicesEnabled and kHeliumUBlockAssetsEnabled are on; revision 9 now defaults native adblock on, so the same path is active by default in the Helium builds. Both Chromium desktops already force bundled-only lists and make `Refresh` a no-op via `adblock-offline-desktop.patch` (`fe2308d`). The build has no Helium-infrastructure dependency, but the running Helium browser still does, and the lists it blocks with can drift from the pinned helium-filters bundle. The Linux Helium r10 package makes the same request: `check_net_log` in `scripts/desktop_checks.py` finds `imput.net` in its net log.
- **Recommendation:** Decide whether refreshed lists come from the pinned bundle only (disabling the remote refresh source, as `adblock-offline-desktop.patch` does for Hydrogen) or from the upstream list URLs fetched directly. Then default the Helium services prefs accordingly in a local patch and prove with a net log that a fresh profile makes no request to imput.net; if CHB-21 retires Helium, this ticket closes with it.
- **Fix with:** none
- **Effort:** S

### CHB-23 · P3 · Share the helpers the build scripts copy (was DSLP-6)

- **Area:** Build scripts · deduplication
- **Where:** scripts/*.py (digest in 9 files: lockcheck, build-static-helpers, linux_product, package-runtime, qualify-package, runtime_install, stage-runtime, verify-environment, write-environment-metadata; read_json in 8: lockcheck, macos_backend, prepare-helium, prepare-source, release_assets, sources_lock, verify-source, verify_macos_ci; sha256 in 4: macos_backend, prepare-helium, prepare-source, verify_macos_ci; stream_command/run/atomic_json in script_support.py and macos_backend.py)
- **Problem:** The same file digest, JSON read, JSON write and process-streaming helpers are written out in each entrypoint. The two `stream_command` copies have already diverged: `macos_backend.py` enforces a timeout, `script_support.py` has none, and `atomic_json` is duplicated. `script_support.py` ships in the builder image beside every entrypoint, so image scripts can share it; only the macOS and host-only scripts may import buildlib.
- **Recommendation:** Move digest, read_json and atomic JSON writes into script_support.py and make macos_backend use its own typed variants only where the error type differs. Keep the image scripts stdlib-only. Accept: one definition of each helper; make test and make test-ci pass.
- **Fix with:** deduplicate
- **Effort:** M

### CHB-24 · P3 · Stop macos_backend.main rebinding module globals (was DSLP-7)

- **Area:** macOS backend · types
- **Where:** scripts/macos_backend.py (main, DEFAULT_PROFILE, LOCK_RELATIVE, WorkLayout.__init__)
- **Problem:** main declares global DEFAULT_PROFILE, LOCK_RELATIVE and rebinds them from --profile before any WorkLayout is built; WorkLayout.output and the lock loader read the globals. Importing the module and calling a phase function behaves differently from running main, and the tests only pass because the default profile is the one they use.
- **Recommendation:** Carry the profile and lock path on WorkLayout (or a small frozen profile value) and drop the globals. Accept: no global statement in macos_backend.py; test_macos_backend covers both macos-release and macos-helium-release layouts.
- **Fix with:** make-invalid-states-unrepresentable
- **Effort:** M

### CHB-25 · P3 · Kill the whole process group when stream_command times out (was DSLP-8)

- **Area:** macOS backend · lifecycle
- **Where:** scripts/macos_backend.py (stream_command)
- **Problem:** The timeout now fires on a silent command, but it terminates only the direct child. A phase such as pnpm run test:browser spawns descendants that keep the stdout pipe open, so the reader loop can still block until they exit. Not reproduced with a real tree; the design leaves it open. Moving the child to a new session would stop Ctrl-C reaching it, so the fix needs an explicit interrupt path.
- **Recommendation:** Start the child in its own process group, kill the group on timeout and on KeyboardInterrupt, and test with a shell that backgrounds a sleeper. Accept: the test fails before and passes after, in under 15s.
- **Fix with:** lifecycle-concurrency
- **Effort:** S

### CHB-26 · P3 · Replace dict[str, Any] build documents with typed models (was DSLP-9)

- **Area:** Build scripts · types
- **Where:** scripts/macos_backend.py (about 60 dict[str, Any] sites), scripts/verify_macos_ci.py, scripts/macos_helium.py, JsonObject in scripts/script_support.py, tests/typing_witnesses.py
- **Problem:** Phase reports, locks and manifests are untyped JSON dicts, so ty at unsound-return-statement reports 17 sites where Any from json.loads is returned as str, list[str] or tuple[int, int, int]. The rule stays off for that reason (6 more hits are typeshed re.Match.group noise).
- **Recommendation:** Model the lock, doctor report, package report and release manifest as TypedDict or dataclasses validated at the read boundary, then adopt unsound-return-statement. Accept: the 17 sites fixed with a witness each; rule at error.
- **Fix with:** typing-audit
- **Effort:** L

### CHB-27 · P3 · Test the macOS backend entry point and its exit codes (was DSLP-10)

- **Area:** macOS backend · tests
- **Where:** scripts/macos_backend.py (parse_arguments, main), tests/test_macos_backend.py
- **Problem:** main maps MacOSFailure to exit 1, KeyboardInterrupt to 130 and unknown commands to a failure, rejects --headed-reference outside test-staged and any profile but the two macOS ones. Only ./chromium-build forwarding of one flag is tested now; no test calls main.
- **Recommendation:** Add main-level tests with a temporary work root: each rejected argument, exit codes 0, 1 and 130, and the work-lock release. Prove one injected fault. Accept: the Verification section lists the test for the macOS backend entry.
- **Fix with:** test-audit
- **Effort:** S

### CHB-28 · P3 · Measure and test the Linux image scripts on a Linux host (was DSLP-11)

- **Area:** Linux builder · tests
- **Where:** scripts/ gates A to F, prepare-source*.py, prepare-helium.py, stage-runtime.py, package-runtime.py, test-functional*.py, verify-*.py, build-static-helpers.py, static_package_helpers.py; tests/run_controller_tests.py linux and linux-builder groups
- **Problem:** About 20 scripts run only inside the builder image and sit at 0% to 25% in the macOS group coverage; the linux and linux-builder groups cannot run on Darwin, so this pass measured nothing for them and could not mutate them. CI's `linux-builder-tests` matrix in `.github/workflows/ci.yml` now runs `make test-ci` in the image, but without coverage. Needs environment: Linux host, Docker and the builder image.
- **Recommendation:** On a Linux builder run make coverage for the linux group and make test-ci with coverage inside the image; add tests for the 0% gate scripts (verify-environment, run-probes, generate-gn) that need no browser. Accept: per-script coverage recorded; each public gate has a guarding test or a stated reason.
- **Fix with:** test-audit
- **Effort:** L

### CHB-29 · P3 · Add a mutation lane for the release-gating scripts (was DSLP-12)

- **Area:** Release gates · tests
- **Where:** .github/workflows/, Makefile, tests/
- **Problem:** A bounded mutmut run on verify_macos_ci.py is reproducible only by hand (scratch copy with scripts renamed src and a pytest runner) because mutmut 3 needs pytest and a tracked source package; the repository uses unittest. CI workflow changes are out of scope for this pass. No lane or diff-scoped target exists.
- **Recommendation:** Add pytest as a dev dependency from the stuff mirror or a mutmut runner for unittest, qualify the recipe with negative controls in CI, then wire it for verify_macos_ci.py, sources_lock.py and release_assets.py. Accept: lane green with a negative control failing for the intended reason.
- **Fix with:** test-audit
- **Effort:** M

### CHB-36 · P3 · Test source lock digest resolution and download validation

- **Area:** Source locks · tests
- **Where:** scripts/sources_lock.py (download_digests, resolve_sha256, write); tests/test_sources_lock.py
- **Problem:** The source lock writer downloads and hashes missing inputs, validates HTTPS redirects, sizes and SHA-512, and reuses matching prior digests, but the existing tests only exercise the missing digest error without fetching. Regressions could produce an incorrect release source lock.
- **Recommendation:** Add focused tests with controlled responses for digest reuse, successful fetches, rejected redirects and size or SHA-512 mismatches; verify the written lock contains the expected SHA-256.
- **Fix with:** none
- **Effort:** M

### CHB-37 · P3 · Hydrogen still builds and ships Crashpad, which the owner ruled out of scope

- **Area:** Build
- **Where:** scripts/prepare-source-driver.py (DESKTOP_PATCHES lacks the headless-no-crashpad-{handler,runtime,guards,zygote} patches that LOCAL_PATCHES carries); config/patches/headless-no-crashpad-*.patch; scripts/linux_product.py:64 (Desktop.crashpad = chrome_crashpad_handler); scripts/stage-runtime.py:341 (required staged files); config/profiles/chromium-wayland-release.gn (crashpad_http_transport_impl); docs/linux.md (chromium-wayland-release staging list); consumers: bctl tests/qualification/results/2026-11-16-headed-macos/instagram-headed-failure.log (ptrace and tgkill failures under Reactor), bctl TODO.md BCTL-111 (recommends a crashpad minidump), laputa-systems/manganese campaign.md R10
- **Problem:** The owner decided on 2026-11-24 that crash reporting is out of scope for Hydrogen and Manganese. The chromium-wayland-release product still compiles Crashpad, starts chrome_crashpad_handler, and requires it in every staged package. Under Reactor the handler already logs ptrace and tgkill failures, so it adds a process, startup work and kernel surface for no retained use. The headless product already removes Crashpad with four patches, but the desktop series never picked them up.
- **Recommendation:** Rebase the four headless-no-crashpad patches onto Chromium 156 and add them to DESKTOP_PATCHES, drop chrome_crashpad_handler from the desktop's required staged files and Desktop.crashpad, and remove crashpad_http_transport_impl from the profile. Add a Gate D or stage check that fails if chrome_crashpad_handler or a Crashpad initialization path reappears. Bump package_revision, rebuild, and requalify in bctl; update BCTL-111's recommendation to use a debug-symbol build instead of a minidump. Drop Crashpad from CHB-18's candidate list.
- **Fix with:** none
- **Effort:** M

### CHB-22 · P4 · Hydrogen's allocator is unguarded and alternatives are unmeasured; keep PartitionAlloc unless a workload shows a large win

- **Area:** Browser / Allocator
- **Where:** config/profiles/chromium-wayland-release.gn; scripts/verify-gn-args.py (LEAN_DESKTOP, helium_expected: no allocator keys); Gate D metadata gn-args.canonical.txt for chromium-wayland-release (use_partition_alloc, use_partition_alloc_as_malloc, use_allocator_shim, enable_backup_ref_ptr_support, use_raw_ptr_backup_ref_impl all true, is_musl true); config/patches/musl-no-tagging-arm64-156.patch (Hydrogen) and config/patches/helium/helium-partitionalloc-musl-ifunc.patch (Helium)
- **Problem:** Hydrogen builds against musl but does not use musl's malloc: the effective GN args of the chromium-wayland-release builds keep PartitionAlloc-Everywhere with the allocator shim and BackupRefPtr (MiraclePtr) use-after-free mitigation. Nothing asserts this, so a future profile or patch change could silently drop to musl's mallocng and lose BackupRefPtr. Separately, mimalloc 3.7.0 is a credible challenger for ordinary allocations, but replacing PartitionAlloc would lose or weaken BackupRefPtr's protection, and Blink's direct PartitionAlloc use, Oilpan and V8's heaps would be unaffected, so a win must be large and measured on real workloads to justify it.
- **Recommendation:** Now: add use_partition_alloc_as_malloc, use_allocator_shim and enable_backup_ref_ptr_support = true to the chromium-wayland-release contract in scripts/verify-gn-args.py so Gate D fails if they change; that guard is still absent. Later, now that BCTL-59 has qualified and promoted Hydrogen, and only if bctl attributes browser memory or CPU to the general allocator: build three variants from one pinned revision (A production PartitionAlloc; B use_partition_alloc_as_malloc=false and use_allocator_shim=false, musl mallocng for ordinary allocations; C as B with mimalloc 3.7.0 linked or preloaded, confirming actual malloc/free dispatch in browser, zygote and renderer processes, in default and MI_SECURE=CHECKED), compare natively on Linux x86_64 and then in Reactor on bctl's workflow, headed and density benchmarks (workflow time, browser and renderer CPU, p95 action latency, host VM footprint with corrected accounting, retained memory after cycles, renderer churn and stability), and validate sandbox, CDP, adblock and site isolation. Change the default only for a substantial, repeatable per-workload win that justifies giving up BackupRefPtr.
- **Fix with:** none
- **Effort:** M

### CHB-32 · P4 · Lint the shell entrypoints (was DSLP-15)

- **Area:** Build scripts · tooling
- **Where:** Makefile (lint), chromium-build, scripts/*.sh, scripts/rust-host-linker
- **Problem:** make lint runs ruff, ty and the sources_lock.py check on Python only. shellcheck over chromium-build, scripts/*.sh and scripts/rust-host-linker reports 5 warnings (SC1007, two SC2054 on docker --tmpfs words, SC2034 on an unused loop counter, SC2046 in build-rust-toolchain.sh); all benign today, but nothing stops a real one.
- **Recommendation:** Add shellcheck to make lint with the five warnings fixed or annotated, if shellcheck is available in CI. Accept: make lint fails on an injected SC2086.
- **Fix with:** none
- **Effort:** S

### CHB-33 · P4 · Read the Rust components list from the backend in the policy check (was DSLP-16)

- **Area:** macOS release · configuration
- **Where:** scripts/verify_macos_ci.py (verify_preflight), scripts/macos_backend.py
- **Problem:** The nightly now comes from macos_backend.RUST_TOOLCHAIN, but the component list [rust-src, llvm-tools-preview] is still spelled in both files and in the input locks.
- **Recommendation:** Export one constant from macos_backend and use it in the policy check and test fixture. Accept: one definition outside the locks.
- **Fix with:** single-source-of-truth
- **Effort:** S

### CHB-34 · P4 · Needs owner · reconcile the no-linters rule with make lint (was DSLP-17)

- **Area:** Needs owner · AGENTS.md rules
- **Where:** AGENTS.md Working rules and Commands
- **Problem:** The working rules say not to run formatters, linters, hooks or CI, while Commands documents make check-py and make lint as the Python static checks and CI runs them. ruff check and ty check only read files; only formatters rewrite them.
- **Recommendation:** Decide whether the rule means formatters and hooks only, and reword it; this pass ran ruff check and ty check and no formatter.
- **Fix with:** none
- **Effort:** S

