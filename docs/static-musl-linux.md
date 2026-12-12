# Static musl for Linux Chromium

Producer review baseline `62511048` on `master`. The
[Stuff policy at `60d43257`](https://github.com/laputa-systems/stuff/blob/60d43257748adcb05253d72cba85b65e1f031034/docs/policy-development.md#static-musl-for-owned-linux-builds)
requires static musl for every shipped Linux executable, including helpers and
private builds. Shared modules have their own runtime ABI and dependency-closure
obligation. This review covers Chromium and Helium producer code. The
[extensions research campaign](https://github.com/joshuarli/extensions/blob/campaign/research-cloud/docs/roadmap.md#sequence)
owns R3 and the Onefile capture adapter. The producer can use its existing
Onefile interface for acceptance. At review time, GitHub listed zero open PRs,
the producer roadmap listed no active campaign, and the checkout contained one
worktree. Maintainer-local lanes were outside the available inventory.

## Packaged evidence

The newest publicly listed browser packages are the two Helium r6 amd64
prereleases. Their identically named `helium-0.20.3.1-r6-linux-x86_64-musl.tar.xz`
assets have different archive digests. Both matched their SHA-256 sidecars and
acceptance receipts. `readelf -W -h -l -d` over the archive members found 130
x86-64 ELFs and identical header/dependency inventories in both archives.

| Release and producer revision | Archive SHA-256 |
| --- | --- |
| [Helium r6](https://github.com/laputa-systems/chromium-build/releases/tag/helium-0.20.3.1-r6), `d5188f14` (extensions research input) | `61788ea583735fca773aae2b4cce76033bbfb8af7ffb1a238cfd648898f8d462` |
| [Helium r6 Threadripper](https://github.com/laputa-systems/chromium-build/releases/tag/helium-0.20.3.1-r6-threadripper-20261115), `b9f00037` | `1b5f1416683dc653c353b54c8cdc17dbf76c21f5c72e061eb693bed402dbe523` |

| Packaged ELF | `PT_INTERP` | `DT_NEEDED` |
| --- | --- | --- |
| `helium` | `/lib/ld-musl-x86_64.so.1` | 20 entries, including `libc.musl-x86_64.so.1`, NSS/NSPR, GLib/GIO, ATK, Expat, xkbcommon, ALSA, FFmpeg, libffi, GBM and udev |
| `helium_crashpad_handler` | same | `libc.musl-x86_64.so.1` |
| `chrome_sandbox` (archive mode `4755`) | same | `libc.musl-x86_64.so.1` |
| `libEGL.so`, `libGLESv2.so`, `libvk_swiftshader.so` | absent | `libc.musl-x86_64.so.1` |
| `lib/libsoftokn3.so`, `lib/libnssckbi.so`, `lib/libfreebl3.so` | absent | musl libc and additional NSS/NSPR or SQLite dependencies, depending on module |

The release locks select the owned LLVM 23.1.5 amd64 archive with SHA-256
`9e688c32a83b7a54628aa1881802cf435ad49911d2f5ba620e1d6941bb0499c2` and the
Helium GN profile selects musl. The packaged manifests list host musl libc.
The acceptance receipts bind the archives to the historical desktop and
headless behavior checks. Executed linker traces and response files for those
released binaries were unavailable. The ELF headers already disqualify all
three executables under the pinned Stuff verifier.

Current producer locks name [Helium r9](helium-adblock-rust.md#on-by-default-package-revision-9-2026-11-18)
and Chromium 156.0.8078.79 r2. Producer releases and Actions artifacts did not
expose these standalone archives. The r9 receipts give SHA-256 `f832b3f39022a37c24fc9c1b3b3fc3df4b666c8fc20aeca405d706c66a1da799`
for amd64 and `ef2b1831f655ae97c66df47e54b04178da40137cf857d1461ef215ecc9c19de6`
for arm64. The [bctl Hydrogen r2 receipt](https://github.com/joshuarli/bctl/blob/8d1c4200/tests/qualification/results/2026-11-22-release-candidate/README.md#tuple)
gives `0103d7fded225b8c03883cb82fd15887939facafaba33d75d7831dcb2fa926e7`
for amd64 and `04f262a2851abde56d0c38a3abb526f68de0fcab4f8e9481051d7b40d178dfc6`
for arm64. Obtain the original archives and their build receipts from the
maintained build hosts to establish the newer baselines. The inspected r6
bytes establish the public release's linkage only.

## Producer changes to review

1. **Start with the desktop setuid helper on amd64.** Apply the static
   link configuration to `//sandbox/linux:chrome_sandbox`. Keep Chromium's
   launch method and the helper's installed mode. The r3 checkpoint reuses
   the r2 dynamic browser and Crashpad handler. [CHB-37](../TODO.md#chb-37--p3--hydrogen-still-builds-and-ships-crashpad-which-the-owner-ruled-out-of-scope)
   tracks removing crash reporting from the desktop product.
2. **Pin a target-side static sysroot.** Use Clang/LLD and the approved
   Clang-built musl `libc.a`/CRT from the Stuff toolchain. Pin the per-architecture
   source or image digest and inventory the actual archives used at link time.
   [`Dockerfile`](../Dockerfile) currently separates the target musl tools from
   the amd64 build-only glibc runtime used by host tools. Keep Rust proc macros,
   V8 host tools, and `solink`/`solink_module` on their existing link paths.
   [`generate-gn-args.py`](../scripts/generate-gn-args.py) renders a shared
   unbundle toolchain whose `LDFLAGS` feed both executable and shared-library
   links. Scope `-static-pie` to the shipped executable GN targets through a
   Linux-only config. Audit the evaluated `tool("link")` response, including
   the driver-selected `rcrt1.o`, compiler-rt CRT, `libc.a`, C++/unwind, Rust
   grouping and any inherited `-pie` or dynamic-library flags. Preserve
   PartitionAlloc and the existing sandbox and re-exec paths.
3. **Migrate the browser's native dependency graph.** Use
   `chromium-wayland-release` first for the Chromium/Hydrogen desktop graph.
   Its prepared FFmpeg is already bundled statically. The Helium amd64 and
   older Chromium headless system FFmpeg paths still need their own audited
   closure. Select pinned PIC archives explicitly for direct dependencies and
   resolve their private link dependencies against the same target sysroot.
   Preserve ICU data, locale packs, fonts, V8 resources and Ozone behavior.
   Test each runtime-loaded edge below before promoting a static browser.
4. **Gate the installed package.** The desktop
   [`stage-runtime.py`](../scripts/stage-runtime.py) requires a musl interpreter
   on the browser, seeds NSS and graphics modules separately, and follows
   `DT_NEEDED`. The separate headless stage requires both a musl interpreter and
   a nonempty `NEEDED` list. [`package-runtime.py`](../scripts/package-runtime.py)
   writes a shell launcher that locates the package with `readlink -f`, sets
   `LD_LIBRARY_PATH` and the fontconfig paths, then `exec`s the native browser.
   Preserve its relative-path and font behavior. Once the static product is
   ready, separate executable verification from the module-closure audit at
   stage/package time and use the fleet verifier on the extracted archive
   before [`qualify-package.py`](../scripts/qualify-package.py) can issue a
   static acceptance receipt. Keep the existing receipt checks and old archive
   installs valid. An explicit executable inventory derived from the release
   graph, manifest and entrypoints must account for every shipped ELF, including
   anything invoked by `execve`. Static PIE and DSOs can both be `ET_DYN`, and
   current package modes also mark DSOs executable.

## Runtime module blockers

**Graphics.** The amd64 desktop profile stages the Mesa/GBM/DRI closure and
the arm64 desktop profile stages in-tree ANGLE/SwiftShader. Chromium's
[Wayland EGL setup](https://github.com/chromium/chromium/blob/156.0.8078.79/ui/ozone/platform/wayland/gpu/wayland_surface_factory.cc)
uses the default EGL/GLES loader, and its
[GL binding code](https://github.com/chromium/chromium/blob/156.0.8078.79/ui/gl/gl_implementation.cc)
uses native-library loading. Static archives alone leave that lookup in place.
For the fixed backend, test linking the existing backend's PIC objects into
the browser and registering its actual EGL/GLES entry table. Keep the GPU process
and its sandbox. Prove Mesa/DRI or VA-API wherever the current product requires
those paths. Software fallback by itself cannot establish hardware parity.

**NSS.** The browser links NSS/NSPR and stages separate softoken, freebl and
built-in trust modules. Chromium also exposes
[`SECMOD_LoadUserModule`](https://github.com/chromium/chromium/blob/156.0.8078.79/crypto/nss_util.cc)
for PKCS#11 modules. Evaluate an upstream-supported static embedding of the
fixed modules, with explicit registration and the same certificate databases,
integrity and trust behavior. Test initialization, trusted and rejected TLS,
persistent profile certificates, and an actual module-backed signing operation
where PKCS#11 is required. BoringSSL and successful HTTP rendering alone leave
this contract unproved.

An arbitrary vendor driver or PKCS#11 `.so` requires runtime relocation,
symbol resolution and a compatible libc/TLS/callback ABI. Stock static musl
cannot host those ELF modules in process. A fixed built-in backend is feasible
only where it preserves the supported feature and backend contract. If the
product needs interchangeable modules and a supported loader-free module ABI
cannot preserve them, keep that producer migration open. A packaged ELF
interpreter or a dynamically linked helper fails the executable requirement.

## Bounded link proof

The current Chromium amd64 lock's Clang 24.0.0git archive
(`86d53b33007a35695645e3867589a20f6f8aeedd146331e1a2ec8fd371e05ea2`) and the
locked Alpine musl/musl-dev `1.2.6-r3` APKs were downloaded and hash-checked.
With `--target=x86_64-unknown-linux-musl`, `-rtlib=compiler-rt`, LLD, those APKs
as a scratch sysroot, and `-fPIE -static-pie -Wl,--trace`, two small fixture
links emitted x86-64 PIEs with zero `PT_INTERP` and zero `DT_NEEDED`. The trace
names `rcrt1.o`, `clang_rt.crtbegin.o` and the pinned `/usr/lib/libc.a`
(`157676d6e39d0cee23cb58ef3e0c39192d40c340940c6027f3525e92c8bf8c6a`).

- The [existing shared-answer fixture](../tests/probes/shared.c) linked directly
  and produced `shared-ok-42` with an empty environment on a host without
  `/lib/ld-musl-x86_64.so.1`.
- A static host re-executed itself via `/proc/self/exe` and then failed opening
  the same fixture built as a DSO with `dlopen: Dynamic loading not supported`.
  The link trace resolves the static `dlopen.lo` from musl. The matched dynamic
  control loaded that DSO and printed `module-ok-42` using the matching APK
  interpreter in fixture scratch.
- Stuff's unmodified `verify-static-elf --trace` rejected both static fixtures
  on `GCC: (Alpine 15.2.0) 15.2.0` in `.comment`. The locked Alpine `libc.a` and
  CRT are useful witnesses for linkage and the module conflict. Use the
  [Stuff Clang-built musl/CRT recipe](https://github.com/laputa-systems/stuff/blob/60d43257748adcb05253d72cba85b65e1f031034/docker/musl/Dockerfile)
  and compatible native archives to satisfy the actual provenance gate. Keep
  the compiler evidence intact.

### Policy-pinned toolchain proof

The pinned Stuff `musl-toolchain` image index
`sha256:5f6f992eb3c671fde7f41bdd93b07da10ba96bb5a476d99544ad21d6f0dfe9f7`
resolves to amd64 manifest
`sha256:871036117a757037f44397b97c8a43f34aad4075a75aca2bf7c90502e097dc41`.
Its build history identifies the Clang-built musl 1.2.6 layer
`sha256:1d4c1f2d8732d2e05bcc941dab43fdcb0b74c381ac09ccf710e8aa361ea187bd`.
The image index, platform manifest, configuration and downloaded layers were
checked against their registry digests. The two key inputs in that layer are
`/usr/lib/libc.a` (`d43d8385fab1c38dded1b7330966f418aeb172a79a56718011149f3804020880`)
and `/usr/lib/rcrt1.o` (`e5ae15248595d71376acd94043c028efb3ada7c17ec9a2bfefef3d745974c790`).

The same Chromium-pinned Clang driver linked the repository's existing
[C](../tests/probes/c_runtime.c) and [C++](../tests/probes/cpp_runtime.cc)
runtime fixtures using this image's `libc.a` and musl CRT. The scratch sysroot
used the matching locked musl-dev headers and empty compatibility archives
for names such as `libpthread.a`, `libm.a` and `libdl.a`. The C++ fixture used
the image's libc++ headers and `libc++.a`, `libc++abi.a` and `libunwind.a` from
layer `sha256:e6122dc1fa2e9a615da5b8a4010ff42332f3ffd6cdf118ac693456a840f49cdd`.
The target triple, -static-pie, LLD and compiler-rt were the same as in the
first probe. The C++ driver also selected `-stdlib=libc++ -unwindlib=libunwind`
and linked the pinned `-lc++abi`.

Both links emitted x86-64 PIEs with zero `PT_INTERP` and zero `DT_NEEDED`. Each
passed the unmodified policy-commit verifier and the image's verifier with its
own executed link trace. Both ran directly with an empty environment on the
host without `/lib/ld-musl-x86_64.so.1`. The outputs were `c-runtime-ok` and
`cpp-runtime-ok musl`. Those fixtures exercise threads, TLS and atomics, plus
C++ exceptions, RTTI and unwinding. Re-linking the re-exec fixture with this
same musl also passed both ELF checks and confirmed that the static `dlopen`
stub still rejects the DSO. The previously extracted r6 helpers remain
negative controls for `PT_INTERP`.

## Hydrogen amd64 setuid helper checkpoint

The `chromium-wayland-release` profile sets `static_musl_sysroot` to
`/opt/static-musl` on amd64. Only `//sandbox/linux:chrome_sandbox` uses its
Clang-built musl CRT and archives with `-static-pie`. GN's inherited system
library list includes GLib, GModule, GObject, GThread, intl and atomic even
though this helper calls none of them. The private sysroot supplies empty
compatibility archives for those names. The executed linker trace verifies
which archives actually provide object members. Shared-module and host-tool
links retain their original configurations.

The helper image pin is
`ghcr.io/joshuarli/musl-toolchain@sha256:b546c5462504b0d4c30c5eef39e4b68ae46e9aee829db68e0ee09ea9b746b6d9`.
Its amd64 manifest is
`sha256:113b63f03091d8d1f847ffbd42dfc1a2b12017bcc977aea6fd427e94b2fcc0dd`.
[Stuff #334](https://github.com/laputa-systems/stuff/pull/334) fixes the musl
startup path that left the static PIE's RELRO pages writable. The archive
gate uses [Stuff `verify-static-elf` at `41021d63`](https://github.com/laputa-systems/stuff/blob/41021d63d56cc9343e86954f060d1d1cf576daa4/docker/musl/verify-static-elf),
SHA-256 `fd5290a86575b23431508282379b174850cbe59aed99b5af2584a31e5801e631`.
That verifier accepts in-tree Rust standard library archives under its
provenance rule and still checks the packaged executable and linker trace.

Run the [Linux build phases](linux.md#amd64-static-setuid-helper) on a prepared
r2 tree. Gate D regenerates GN files and `static-helpers` builds only
`chrome_sandbox`. The r3 package keeps the r2 `chrome` and dynamic
`chrome_crashpad_handler`; CHB-37 owns the handler's removal. A passing helper
gate qualifies this executable only. The package still requires a musl
interpreter and the original browser acceptance checks.

### Verify a helper-only candidate

```sh
python3 scripts/qualify-package.py --archive "$candidate_archive" \
  --verify-static-helpers "$builder_evidence/provenance.json" \
  --helper-architecture amd64 --helper-source-revision "$producer_revision" \
  --static-elf-verifier "$pinned_stuff_checkout/docker/musl/verify-static-elf"
```

Supply the full expected producer Git revision independently of the evidence
file. The builder records the actual LLD trace and Ninja response file under
`/work/metadata/static-helpers/`. The preflight checks the archive checksum,
checks the manifest hash and size and tar mode `4755` against the sandbox
member, then runs the pinned verifier with `--machine x86_64`, `--sha256`
and that member's executed trace. The schema 1 `provenance.json` binds the
source revision, toolchain image, Clang archive, helper bytes and trace.
Ordinary `--report` qualification still issues the browser acceptance receipt.

The extracted-package gate checks the full page-aligned `PT_GNU_RELRO` span
at `main`, after startup has applied protections and before helper code
executes. On Threadripper, r3 mapped `[0x15000, 0x16000)` as `r--p`,
matching r2's permissions on `[0x11000, 0x12000)`. These addresses are
relative to each executable's load bias. The old static-toolchain control
mapped its RELRO page `rw-p`.

The gate also starts the extracted package headless in each sandbox mode,
requires renderer `NoNewPrivs=1`, `Seccomp=2` and a nested PID namespace, and
checks clean CDP shutdown. See the [host commands](linux.md#amd64-static-setuid-helper).

## Static browser startup constraint

`base/files/scoped_file_linux.cc` interposes `close()` and resolves libc's
implementation through `dlsym(RTLD_NEXT, "close")`. Static musl returns NULL.
A static executable that pulls the interposer from `//base`, including a
future static browser, can exit 133 during startup. The experimental
`chrome_crashpad_handler` linked at producer `3525b8a` reproduced this with
the diagnostic `close symbol missing` when started by the browser.
[CHB-40](../TODO.md#chb-40--p2--make-chromiums-close-interposer-work-in-static-linux-executables)
tracks preserving the descriptor ownership checks in the static browser.

## Owner acceptance on Linux

Run on the maintained unprivileged Linux hosts for every shipped architecture
and profile, using the exact candidate archive. Start with amd64 Chromium
Wayland in headless mode, then qualify its Wayland path and the remaining
products and architectures before their promotion.

1. **Archive and link evidence.** After Gates D/F, save the executed final
   linker traces, maps, response files and compiler/CRT/archive digests for the
   browser and every helper. Bind them to the image digest, source revision and
   each extracted file's SHA-256. Require expected ELF machine and executable
   kind, zero `PT_INTERP`, zero `DT_NEEDED`, and a clean pinned
   [Stuff `verify-static-elf`](https://github.com/laputa-systems/stuff/blob/60d43257748adcb05253d72cba85b65e1f031034/docker/musl/verify-static-elf)
   result for each executable. Separately verify any remaining module's ABI and
   transitive dependencies with a positive module-use fixture. Keep an r6
   dynamic archive as a failing control.
2. **Loader-free launch and process isolation.** Run the installed shell
   entrypoint with a static test shell/readlink and run the native entrypoint
   directly in a test runtime whose filesystem has neither the musl interpreter
   nor a host libc. Clear loader-related environment overrides and trace the
   process tree, file opens and mapped files. Verify browser, zygote, renderer,
   GPU and utility re-exec from the package. Use the existing CDP process check
   and record renderer `NoNewPrivs=1`, `Seccomp=2` and distinct PID/user/network
   namespace evidence for the supported sandbox. Run with the normal sandbox
   switches and ordinary user namespace policy.
3. **Real helpers.** Preserve `chrome_sandbox` installation and ABI checks.
   Exercise the actual fallback helper where the product supports that path on
   an already provisioned maintained test host. Observe the real Crashpad
   executable start from the archive and confirm a controlled disposable crash
   writes its local minidump without upload. A `--version` run is startup
   evidence only.
4. **Behavior and shutdown.** Run `test-fast` and `test-staged`, then generate
   the archive-bound qualification receipt from the extracted-archive reports.
   Verify ICU `Intl`/locale rendering, fonts, HTTPS trust and hostname resolution
   in controlled fixtures, and the real graphics/module checks for the profile.
   Exercise `pnpm dl onefile save <loopback-fixture> --cdp-url <candidate-url>`
   through the existing Onefile client and confirm the archived document and
   byte-identical local images render after offline relocation. Require clean
   `Browser.close`, process-group exit and zero surviving children or unexpected
   `SIGSYS` exits. Record desktop Wayland and headless outcomes separately.
