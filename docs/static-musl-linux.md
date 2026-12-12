# Static musl for Linux Chromium

**Review only.** Producer baseline `62511048` on `master`. The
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

1. **Start with the two native desktop helpers on amd64.** The staged Chromium
   executable is `chrome`, re-executed for process roles. The separate native
   helpers are `chrome_crashpad_handler` and `chrome_sandbox`. Helium's first
   two names are `helium` and `helium_crashpad_handler`. Add an executable
   link config to the actual helper GN targets (`//sandbox/linux:chrome_sandbox`
   and `//components/crash/core/app:chrome_crashpad_handler`, with Helium's
   prepared output name). Keep their current code, transport, launch method,
   and installed modes. Exercise the real crash handler before changing the
   browser link. CHB-37 is a separate Crashpad scope decision. This migration
   preserves the currently shipped helper.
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

## Static browser design

Status: open. The owner has yet to review the design. The experiment table
records the Threadripper results from standalone fixtures and the existing
Hydrogen r2 archive. Static browser builds and Cloud proof are pending.

- **Cloud capture product:** headless x86-64 Hydrogen for the extensions
  research campaign (R0 setup check, R3 Onefile capture) in Codex Cloud.
- **bctl headed product:** Wayland Hydrogen for the bctl appliance on
  Reactor. It follows the Cloud product and keeps its own gates.

Both products take the same static runtime, graphics backend and certificate
decisions. They differ in Ozone platforms, xkbcommon, libwayland and libffi,
Crashpad, and the GN output they ship.

### Sources and baseline

Paths are relative to read-only checkouts at these revisions. `path:N` is a
line number in that tree.

| Tree | Revision |
| --- | --- |
| [Chromium](https://github.com/chromium/chromium/tree/156.0.8078.79) | `156.0.8078.79` (`a21ce95c`) |
| [ANGLE](https://chromium.googlesource.com/angle/angle/+/127e783de33425c27a70a3f48da9d9202d6a0745) | `127e783d` (Chromium DEPS) |
| [SwiftShader](https://swiftshader.googlesource.com/SwiftShader/+/1e80438d2b93ef36a7c05f8d2b81233bac0e3d16) | `1e80438d` (Chromium DEPS) |
| [Vulkan-Loader](https://github.com/KhronosGroup/Vulkan-Loader/tree/3270cf8a1349306f0ddee1b500ee2b0d552e1c82) | `3270cf8a` (Chromium DEPS) |
| [Dawn](https://dawn.googlesource.com/dawn/+/8114a24a35eed1db88d1d897e8bd193a8c334712) | `8114a24a` (Chromium DEPS) |
| [musl](https://git.musl-libc.org/cgit/musl/tree/?h=v1.2.6) | `v1.2.6`, the version Stuff's musl image builds unpatched |

The two Hydrogen r2 archives in the
[bctl receipt](https://github.com/joshuarli/bctl/blob/8d1c4200/tests/qualification/results/2026-11-22-release-candidate/README.md#tuple)
matched their SHA-256 sidecars and were inspected with `objdump -p`.
Both passed the same eleven checks in their `.acceptance.json` sidecars.

| Archive | `chrome` `DT_NEEDED` | Bundled shared objects |
| --- | --- | --- |
| amd64 r2 (`0103d7fd`) | 16: `libglib-2.0`, `libgobject-2.0`, `libgio-2.0`, `libnspr4`, `libnss3`, `libnssutil3`, `libsmime3`, `libatk-1.0`, `libatk-bridge-2.0`, `libatspi`, `libexpat`, `libxkbcommon`, `libffi`, `libgbm`, `libudev`, `libc.musl-x86_64` | 69: 63 in `lib/`, including Mesa 26.1.6 (`libgallium`, `libLLVM.so.22.1`), X11/xcb, `libdrm*`, `libstdc++.so.6` and `libgcc_s.so.1`, plus six beside `chrome` |
| arm64 r2 (`04f262a2`) | 8: `libminigbm.so`, `libnspr4`, `libnss3`, `libnssutil3`, `libsmime3`, `libexpat`, `libxkbcommon`, `libc.musl-aarch64` | 13 in `lib/` (the NSS closure with SQLite, expat, xkbcommon) plus the same six and `libminigbm.so` |

The arm64 archive is the
[pure branch](../scripts/generate-gn-args.py) of `chromium-wayland-release`:
`use_glib`, `use_gio`, `use_udev`, `use_system_libffi`, `use_system_minigbm`
and `use_vaapi` false, SwiftShader on. On this source tree that branch
already removes GLib, GIO, ATK, AT-SPI, udev, libffi and Mesa from a
qualified Wayland browser. The six objects beside `chrome` in both
archives are `libEGL.so` and `libGLESv2.so` (two identical stubs),
`libvulkan.so.1`, `libvk_swiftshader.so`, `libVkICD_mock_icd.so` and
`libVkLayer_khronos_validation.so`.

### Dependency dispositions

Every remaining edge is removed or linked into the executable. Nothing is
loaded at run time.

| Edge | Disposition | Mechanism | Product impact |
| --- | --- | --- | --- |
| `libglib-2.0`, `libgobject-2.0` | Removed | `use_glib=false` | `MessagePumpEpoll` replaces `MessagePumpGlib` (`base/message_loop/message_pump_for_ui.h:44-47`). |
| `libgio-2.0` | Removed | `use_gio=false` | No GNOME proxy settings through GSettings (`net/proxy_resolution/proxy_config_service_linux.cc:242-`). `--proxy-server` and the proxy environment variables still apply. |
| `libatk-1.0`, `libatk-bridge-2.0`, `libatspi`, bundled `libdbus-1` | Removed | `use_atk = use_glib` (`build/config/ui.gni:42`) | No AT-SPI accessibility. It already had no session bus with `use_dbus=false`. |
| `libudev` | Removed | `use_udev=false` | No Gamepad API, WebHID, WebUSB or WebSerial devices. Their Linux backends need udev (`device/gamepad/BUILD.gn:112`, `services/device/hid/BUILD.gn:50`, `services/device/usb/BUILD.gn:124`, `services/device/serial/BUILD.gn:11`). |
| `libffi` | Static archive, headed only | `use_system_libffi=false` links `-lffi_pic` (`build/config/linux/libffi/BUILD.gn`), which `scripts/build-pure-runtime.sh` already builds for arm64 | None. In-tree libwayland is its only user. |
| `libexpat` | Static archive | `scripts/build-pure-runtime.sh` already builds the pinned expat, with `--disable-static`. Build a PIC `libexpat.a` instead. `third_party/expat/BUILD.gn:21` keeps `libs = [ "expat" ]` on Linux, which a `-static-pie` link resolves to the archive, so Chromium needs no patch. | None. Bundled fontconfig parses its configuration with it. |
| `libxkbcommon` | Static archive, headed only | The same script builds the pinned xkbcommon with Meson's default shared library. Add `-Ddefault_library=static`. | None. Wayland keymaps arrive from the compositor. The Cloud product sets `use_xkbcommon=false`. |
| `libgbm` (amd64), `libminigbm.so` (arm64) | Removed | `use_wayland_gbm=false` (`ui/ozone/platform/wayland/wayland.gni:12`) and `use_system_minigbm=false`. In-tree minigbm is a `shared_library` (`third_party/minigbm/BUILD.gn:60`), so it cannot stay. | No dmabuf buffers on Wayland. Presentation uses `wl_shm`, below. |
| NSS and NSPR, with `libsoftokn3`, `libfreebl*`, `libnssckbi`, `libplc4`, `libplds4`, `libsqlite3` | Removed | [Certificates](#certificates-without-nss) | Client certificates and user trust anchors |
| Mesa and its closure | Removed | [Graphics](#graphics) | Software rendering only |
| `libstdc++.so.6`, `libgcc_s.so.1` | Removed | Only Mesa's `libgallium`, `libLLVM` and `libSPIRV-Tools` need them. Chromium links its in-tree libc++, libc++abi and libunwind (`use_custom_libcxx`, `use_custom_libunwind`), the path the C++ preflight fixture proved. | None. The link trace must name no `libstdc++`, `libgcc_s` or `libgcc_eh`. |
| `libvulkan.so.1`, `libvk_swiftshader.so`, `vk_swiftshader_icd.json` | Linked | [Graphics](#graphics) | None |
| `libEGL.so`, `libGLESv2.so`, `libVkICD_mock_icd.so`, `libVkLayer_khronos_validation.so` | Not shipped | The EGL and GLES files are `use_angle_stubs` placeholders (`ui/gl/BUILD.gn:62`). The Vulkan files are ANGLE data dependencies for tests and debug layers. | None. Nothing loads them in a release browser. |
| `libc.musl-*.so.1` | Static | `-static-pie` with Stuff's Clang-built `libc.a` and `rcrt1.o` | [Runtime](#static-runtime-sandbox-and-zygote) |

`scripts/build-pure-runtime.sh` runs only for arm64 Wayland builds today (line 4). The static
builds run it on both architectures, for `headless-release` too, and drop its
NSS, NSPR, SQLite and zlib shared libraries.

`use_glib` and `use_udev` also set global defines
(`USE_GLIB=1`, `USE_UDEV`, `build/config/BUILD.gn:54-62`). See
[build strategy](#build-strategy) for what that costs.

### Graphics

**Decision:** ANGLE stays linked into the executable and uses only its Vulkan
backend, with SwiftShader linked in as that backend's Vulkan implementation.
The Cloud product composites in software and renders WebGL on SwiftShader.
The headed product does the same or composites on SwiftShader too, as E-G4
decides. Native EGL, Mesa, hardware GPUs and VA-API are out.

ANGLE is already static. `use_static_angle` defaults to true
(`ui/gl/features.gni:10`), and `LoadDefaultEGLGLES2Bindings` binds
ANGLE through the linked `EGL_GetProcAddress` unless
`--use-dynamic-angle` is passed (`ui/ozone/common/egl_util.cc:141-170`).
Only the native `kGLImplementationEGLGLES2` path in that function calls
`dlopen` on `libEGL.so.1` and `libGLESv2.so.2`. The
remaining runtime loads sit below ANGLE:

| Load | Site | Static disposition |
| --- | --- | --- |
| ANGLE's GL backend opens the system EGL (Mesa in amd64 r2) | ANGLE `src/libANGLE/renderer/gl/egl/FunctionsEGLDL.cpp:46` | `angle_enable_gl=false` (ANGLE `gni/angle.gni:230`) compiles it out |
| ANGLE's Vulkan backend opens `libvulkan.so.1` | `OpenLibVulkan`, ANGLE `src/common/vulkan/libvulkan_loader.cpp:18`, called only under `ANGLE_SHARED_LIBVULKAN` (`src/libANGLE/renderer/vulkan/vk_renderer.cpp:2529`) | `angle_shared_libvulkan=false` (`gni/angle.gni:190`) |
| The Vulkan loader opens the ICD named by `vk_swiftshader_icd.json` | Vulkan-Loader `loader/vk_loader_platform.h:418` | No loader: `angle_vulkan_loader_dir` (a GN argument, `gni/angle.gni:395`) points at a first-party directory whose `libvulkan` target is SwiftShader's `swiftshader_libvulkan_static` (SwiftShader `src/Vulkan/BUILD.gn:234`) |
| SwiftShader's Wayland surface looks up `wl_proxy_marshal` through `RTLD_DEFAULT`, then opens `libwayland-client.so.0` | SwiftShader `src/WSI/libWaylandClient.cpp:143-151` | Not used. Chromium presents through shared memory, below. |

With `angle_shared_libvulkan=false`, ANGLE calls `vkGetInstanceProcAddr` and
the core entry points as link-time symbols. SwiftShader's `libVulkan.cpp`
defines them (`vkGetInstanceProcAddr` at line 760), so no loader and no
manifest are needed and no ANGLE source changes. amd64 moves to
`enable_swiftshader=true` with the pure branch. `//ui/gl` still lists
`libvk_swiftshader.so` and `vk_swiftshader_icd.json` as data dependencies
(`ui/gl/BUILD.gn:229-232`). Nothing loads them, and the package omits them.

With SwiftShader selected, ANGLE's `ScopedVkLoaderEnvironment` changes into
its module directory and sets loader environment variables (ANGLE
`src/common/vulkan/vulkan_icd.cpp:131-160`). `angle::GetModuleDirectory`
uses `dladdr`, which static musl stubs, so it returns the current directory
(`src/common/system_utils_posix.cpp:42-60,151-186`). The change of directory
still succeeds, no loader reads the variables, and ANGLE still selects the
device by SwiftShader's vendor and device IDs (`vulkan_icd.cpp:73-96`). E-G2
checks the device ANGLE reports.

The fallback, if SwiftShader lacks an entry point ANGLE expects from a
loader, is to link the Vulkan-Loader statically and pass SwiftShader's
`vk_icdGetInstanceProcAddr` through `VK_LUNARG_direct_driver_loading`
(supported at this loader revision, `loader/loader.c:1669`). That needs an
ANGLE patch to chain the structure. Use it only if E-G2 fails on a missing
symbol.

**Presentation.** Neither product needs window-system GL. `headless_shell`
defaults to `--use-gl=angle --use-angle=swiftshader-webgl`
(`headless/lib/headless_content_main_delegate.cc:261-268`). For that switch
`ComputeGpuFeatureInfoForSoftwareGL` turns GPU compositing off
(`gpu/config/gpu_util.cc:635-637`), so the compositor draws in software and
SwiftShader serves only WebGL. On Wayland, both SwiftShader modes present
through shared memory with no GBM, `libwayland-egl` or SwiftShader surface:

- `--use-angle=swiftshader-webgl`: software compositing into
  `WaylandCanvasSurface` shared-memory buffers.
- `--use-angle=swiftshader`: GPU compositing on SwiftShader.
  `GLOzoneEGLWayland::CreateViewGLSurface` returns a
  `GLSurfaceEglReadbackWayland`, which reads each frame back into shared
  memory (`ui/ozone/platform/wayland/gpu/wayland_surface_factory.cc:113-122`).

The amd64 r2 composited on Mesa through ANGLE's GL backend, which the static
build compiles out. The headed product therefore passes one of these switches
explicitly, and E-G4 chooses which.

**Ozone.** The Cloud product builds `ozone_platform="headless"` only, as
`build/args/headless.gn` does. The headed product keeps today's Wayland and
headless platforms with X11 off. Drop `headless-native-egl-llvmpipe.patch`,
which adds `kGLImplementationEGLGLES2` to the headless platform. Wayland
already allows only ANGLE implementations
(`ui/ozone/platform/wayland/gpu/wayland_surface_factory.cc:223-231`).

**Loads that stay compiled and fail softly.** Static musl's `dlopen` returns
null with an error, so these sites lose a feature without crashing. E-G1 and
the slice gates check that.

- `LoadLibrariesForGpu` (`content/common/gpu_pre_sandbox_hook_linux.cc:675-694`)
  ignores failed Vulkan preloads. It returns false only for NVIDIA policies,
  which need PCI detection that `use_libpci=false` removes.
- Dawn returns an error when opening `libvulkan.so.1` or SwiftShader's
  library fails. Device discovery consumes the error, logs a warning once,
  and skips the failed Vulkan instance. This removes Vulkan adapters when
  both opens fail. WebGPU enumeration across Chromium's configured backends
  remains a product check. [Dawn `BackendVk.cpp` lines 349–383 and 590–615](https://dawn.googlesource.com/dawn/+/8114a24a35eed1db88d1d897e8bd193a8c334712/src/dawn/native/vulkan/BackendVk.cpp#349).
- Component-delivered libraries (on-device ML, shape detection, SODA, WebNN
  LiteRT) are absent because Hydrogen ships no component updates.

**Rejected.**

- Static Mesa (llvmpipe): Mesa's gallium and LLVM bring a GCC C++ runtime
  beside Chromium's libc++ and an internal driver loader. Upstream supports
  neither in one static image, and Mesa pulls X11, xcb and libdrm.
- Hardware GPU and VA-API (`use_vaapi=false`): vendor drivers and libva
  drivers are runtime-loaded modules.
- In-process GPU (`--in-process-gpu`) to avoid loading: weakens process
  isolation (owner constraint).

**Impact.** WebGL vendor and renderer strings become SwiftShader's on amd64,
as they already are on arm64 and on Reactor. bctl's honest-persona rule
accepts that, and its GPU work stays deferred. No Vulkan adapter is
expected from Dawn with these library loads unavailable.

### Certificates without NSS

**Decision:** set `use_nss_client_certs=false` and
`use_nss_server_certs=false` (`crypto/features.gni:9-18`). `use_nss_certs`
follows. Server authentication uses the Chrome Root
Store compiled into `TrustStoreChrome` and the builtin verifier, with no
platform store. `chrome_root_store_only` is already true on Linux
(`net/features.gni:56`). TLS and WebCrypto stay on BoringSSL.

Upstream assumes NSS on Linux in two places:

1. `net/cert/internal/system_trust_store.cc:251-430` defines
   `CreateSslSystemTrustStoreChromeRoot` for NSS, macOS, Fuchsia, Windows
   and Android only, so the Cloud product fails to link. Add a Linux branch
   that returns the upstream `CreateChromeOnlySystemTrustStore` (line 220),
   which already builds the trust store with a null platform store.
2. `ProfileNetworkContextService::CreateClientCertStore` ends in
   `#error Unknown platform.`
   (`chrome/browser/net/profile_network_context_service.cc:1281-1307`). Add
   the Android shape for Linux: `GetWrappedCertStore` over
   `net::ClientCertStoreEmpty`. Only the headed `chrome` compiles it.

The rest is already guarded. `crypto::EnsureNSPRInit` is under
`USE_NSS_CERTS` (`content/browser/browser_main_loop.cc:592`), and
`net/BUILD.gn:1687-1720` drops the NSS sources and configuration. E-NSS-1
finds any compile fallout outside these two files.

**What is lost:**

- Trust anchors that users or administrators added to NSS databases such as
  `~/.pki/nssdb`. The `CAPlatformIntegrationEnabled` policy
  (`components/policy/resources/templates/policy_definitions/CertificateManagement/CAPlatformIntegrationEnabled.yaml`)
  has nothing to read. The headed product can trust a local root through the
  `CACertificates` policy (`CACertificates.yaml` in the same directory).
  `headless_shell` reads no policy.
- Client certificates from NSS databases, PKCS#11 tokens and smart cards
  through `SECMOD_LoadUserModule`, and PKCS#12 import. A server that
  requests a client certificate gets none.
- The NSS sections of the certificate manager.

Nothing in the Cloud capture workflow or bctl's named workflows uses those.
Root store contents, CT enforcement and CRLSet handling are unchanged.

This matches the fleet's NSS- and OpenSSL-free direction.
[manganese](https://github.com/laputa-systems/manganese/tree/29a24c9ab27d920cfe831157d273aea28e69c246/crates)
already has an NSS-free Rust stack: `cert-verify` on the owned webpki fork
and graviola, whose `data/trust-data.txt` records Chrome
`156.0.8078.79`, Chrome Root Store version 40 and the CT log list, and
`tls-client` on the owned rustls fork with graviola. It does not replace
Chromium's C++ network stack. Its trust data and the Chromium build carry the
same root store version, so their anchor sets can be compared directly.

### Static runtime, sandbox and zygote

The owner requires the sandbox, zygote, seccomp-bpf policies, namespace and
setuid sandboxes, and site and process isolation to stay as they are. These
options are rejected:

| Option | Reason |
| --- | --- |
| `--no-sandbox`, running the browser as root | Removes the sandbox. Cloud runs as root, so its setup must start the browser as an unprivileged user. |
| `--no-zygote`, `--single-process` | Removes fork-without-exec isolation or process isolation |
| `--disable-seccomp-filter-sandbox`, `use_seccomp_bpf=false` | Removes seccomp-bpf |
| New syscalls or parameter rules in a policy for the static runtime | Relaxes a policy |
| `--in-process-gpu`, in-process network service | Moves a sandboxed service into the browser process |

**What static linking changes.** Process start differs. Sandboxed execution
does not.

- **Start, before any sandbox.** The kernel maps one `ET_DYN` image with no
  `PT_INTERP`. `rcrt1.o` applies relative and `DT_RELR` relocations
  without syscalls (musl `ldso/dlstart.c`). `static_init_tls` maps the
  initial TLS block with one anonymous `mmap` when the executable's TLS
  exceeds musl's built-in block, then `__init_tp` sets the thread pointer
  and calls `set_tid_address` (musl `src/env/__init_tls.c:14-22,82-149`).
  The dynamic loader makes the same calls through its own allocator. No
  shared object is opened or mapped. The browser, zygote,
  GPU and utility processes engage seccomp after start, and renderers fork
  from an already initialized zygote image.
- **After the sandbox engages.** Thread creation is the same libc code:
  `mmap`, the guard `mprotect`, `clone` with the flag set
  `musl-seccomp-clone-detached.patch` already allows, and the `membarrier`
  registration `musl-seccomp-membarrier.patch` already allows. `dlopen`,
  `dlsym` and `dladdr` become userspace stubs that make no syscall, so a
  library load no longer reaches the policy or the broker. vDSO clock reads, PartitionAlloc's
  replacement of `malloc`, and musl's internal allocator are the same code
  in `libc.a` and `libc.so`.
- **Stack guard on fork.** `--change-stack-guard-on-fork=enable` rewrites the
  x86-64 thread control block canary at `%fs:0x28`. The block layout is
  the same in static and dynamic musl.
- **Paths.** `FILE_MODULE` and `DIR_MODULE` resolve through
  `/proc/self/exe` (`base/base_paths_posix.cc:41`), so packs, ICU data and
  locales are found as before, and the zygote re-executes the same file.
  musl's static `dladdr` always returns 0, which affects only diagnostics:
  in-process stack symbolization (`base/debug/stack_trace_posix.cc:268`),
  the sampling profiler and memory instrumentation.
- **RELRO.** musl applies `PT_GNU_RELRO` in its dynamic loader only.
  `crt/rcrt1.c`, `ldso/dlstart.c` and `src/env/__libc_start_main.c`
  never call `mprotect`, so a static PIE keeps its relocated read-only
  data writable. E-RT-2 confirms the gap on the pinned amd64 toolchain.
  The browser waits for a fixed musl pin from Stuff's
  [musl-toolchain producer](https://github.com/laputa-systems/stuff/pull/236).
  [Stuff #334](https://github.com/laputa-systems/stuff/pull/334) carries
  the startup fix. A rebuilt, qualified image pin is still pending.
- **Setuid fallback.** `chrome_sandbox` becomes static in the helpers lane.
  Content finds it through `CHROME_DEVEL_SANDBOX` or
  `<exe dir>/chrome-sandbox` (`sandbox/linux/suid/client/setuid_sandbox_host.cc:110-138`).
  The package ships it as `chrome_sandbox`, so a host without unprivileged
  user namespaces installs it root-owned and setuid and names it through
  `CHROME_DEVEL_SANDBOX`.

**Proof of no relaxation.** A candidate passes only with all three:

1. **Source.** The eight existing musl sandbox patches
   (`musl-seccomp-clone-detached`, `musl-seccomp-membarrier`, `musl-seccomp-sched-get`, `musl-pwritev2-sandbox`, `musl-gpu-pwritev2-sandbox`, `musl-gpu-sched-affinity-errno`, `musl-gpu-sandbox-broker-tsync`, `musl-sandbox-cmsg-sign-compare`)
   stay byte-identical. The static slices add no patch under `sandbox/`,
   `content/zygote/`, `content/common/*sandbox_hook*` or
   `services/*/*sandbox_hook*`. Diff the prepared tree against the
   control tree over those paths.
2. **Process state.** Renderers show `NoNewPrivs: 1`, `Seccomp: 2` and
   their own PID, user and network namespaces. GPU and utility processes show
   `Seccomp: 2`. The three-instance, 180-second load run reports no
   `Target.targetCrashed` and no `SIGSYS` exit.
3. **Syscall census.** Run the same fixture workload on the dynamic r2
   control and the candidate. Record each sandboxed process type's syscall
   numbers and error returns from outside the sandbox with `perf trace -s`
   or a `raw_syscalls` bpftrace probe. The candidate's set must be a subset
   of the control's, and any `EPERM`, `ENOSYS` or `SIGSYS` seen only in
   the candidate fails it.

**Crashpad.** The handler becomes static in the helpers lane. The client side
changes too: `ProcessReaderLinux::InitializeModules`
(`third_party/crashpad/crashpad/snapshot/linux/process_reader_linux.cc:424-500`)
finds modules only through `DT_DEBUG` and the loader's `r_debug`. A static
PIE has no loader to fill `r_debug`. E-CR-1 reproduced the empty module
list with the packaged handler. [CHB-39](../TODO.md#chb-39--p2--include-the-static-main-executable-in-linux-crashpad-dumps)
tracks reporting the executable found through `AT_PHDR` for static clients
while preserving dynamic module discovery. The
Cloud product keeps the existing `headless-no-crashpad-*` patches and has no
handler. CHB-37 still owns Crashpad scope.

### Fonts, ICU and data files

- `headless_shell` under `build/args/headless.gn` embeds ICU
  (`icu_use_data_file=false`), V8 startup data
  (`v8_use_external_startup_data=false`) and resources
  (`headless_use_embedded_resources=true`). Its package is the executable,
  the `fonts/` tree, `fontconfig/` and a POSIX sh launcher that exports
  `FONTCONFIG_FILE` and `FONTCONFIG_PATH`.
- The headed `chrome` keeps `icudtl.dat`, `v8_context_snapshot.bin`, `snapshot_blob.bin`,
  the packs and the en-US locale beside the executable.
- Both use bundled fontconfig (`use_bundled_fontconfig=true`) with the
  package's Noto tree. No launcher sets `LD_LIBRARY_PATH`. The packaging lane
  owns the launcher and archive layout.
- Name resolution, `/etc/hosts` and `/etc/passwd` behave as before: musl
  reads them directly in both link modes and has no name-service modules.

### Build strategy

Owner direction, 2026-12-12: no multi-hour build per experiment.

1. Keep one prepared source tree on threadripper, one persistent output
   directory per configuration, and the builder's ccache volume between
   runs. Never wipe an output directory between slices.
2. Build only the target a slice needs: the two helpers, then
   `//headless:headless_shell`, then `//chrome:chrome`.
3. Make `headless_shell` with the headless platform and SwiftShader the first
   browser checkpoint. The headed product comes later as a separate product.
4. Use debug-free, non-official arguments for feasibility:
   `is_official_build=false`, `use_thin_lto=false`, `chrome_pgo_phase=0`, `symbol_level=0`.
   Build each product officially once, at final qualification.
5. Settle runtime questions with small fixtures, as the preflight did, before
   touching a browser build.

GN arguments that set global defines or flags change every compile command:
`use_glib`, `use_udev` (`build/config/BUILD.gn:54-62`),
`is_official_build`, `use_thin_lto` and `symbol_level`. Fix them
when an output directory is created and never flip them inside it. The
incremental knobs are the ones confined to buildflag headers or target graphs:
`use_nss_*`, `angle_*`, `enable_swiftshader`, `use_wayland_gbm`, `use_system_libffi`
and the executable-scoped static link configuration. GN wraps compiles in
ccache but not links, so every relink costs its full time.

| Output directory | Arguments | Used by |
| --- | --- | --- |
| `headless-static` | `headless-release`, already debug-free and non-official, plus the incremental knobs | S2, S3 |
| `chromium-wayland-static` | `chromium-wayland-release` pure branch on amd64 with the debug-free overrides | S4 |
| `<profile>-official` | The release profile with static settings | S6 only |

Recorded data points bound the estimates below: a near-cold official arm64
Helium build took 8680 seconds at 17 jobs
([CHB-11 arm64 smoke](chb11-arm64-smoke.md)), and an incremental
native-adblock change took 494 Ninja steps and 14 minutes including the
ThinLTO link ([Helium adblock-rust](helium-adblock-rust.md#first-native-build-2026-11-10)).
The helpers lane reports measured wall time per step. Replace these estimates
with it.

### Experiments

Each experiment has a focused test and a product gate where applicable.
Local fixture and archive runs used amd64 Threadripper.

| ID | Question | Test | Result or pending gate |
| --- | --- | --- | --- |
| E0 | Can Cloud run a static ELF under a sandbox? | In Cloud, as an unprivileged user, run a static fixture that calls `unshare(CLONE_NEWUSER\|CLONE_NEWPID\|CLONE_NEWNET)`, sets `PR_SET_NO_NEW_PRIVS` and installs a seccomp filter. If user namespaces fail, retry through a root-owned mode-4755 static helper. | **Local pass, Cloud pending.** Run `env -i ./sandbox-static`. User, PID and network namespace IDs changed. The child printed `pid=1 no_new_privs=1 seccomp=2 getppid=-1 errno=1`. Cloud stays parked if neither sandbox path works. |
| E-RT-1 | Does PartitionAlloc's `malloc` replacement link statically? | Fixture that defines the `malloc` family as the shim does and calls `strdup`, `getline` and `pthread_create`, linked `-static-pie` against the pinned `libc.a` | **Fixture passed.** Run `nm --defined-only allocator-static \| rg ' (malloc\|free\|calloc\|realloc)$'` and `env -i ./allocator-static`. Four strong definitions linked with the pinned archive. Output was `strdup=1 getline=2 thread=1 frees=3`. The full PartitionAlloc link and its glibc symbol guards (`allocator_shim.cc:53`) still need S2. |
| E-RT-2 | Is RELRO applied in a static PIE? | Fixture with a live function-pointer table in `.data.rel.ro` that checks its `/proc/self/maps` permissions | **Gap confirmed.** Run `readelf -WS relro-static`, `readelf -Wl relro-static`, `env -i ./relro-static` (exit 1) and `env -i ./relro-dynamic` (exit 0). The static table was inside `PT_GNU_RELRO` and mapped `rw-p`. The dynamic control mapped it `r--p`. Both called the pointer and returned 42 from its target. |
| E-BC-1 | Does Reactor execute a static PIE? | Boot the preflight C fixture in a Reactor guest through bctl's harness. Its exec path starts an `ET_DYN` image without `PT_INTERP` at its entry point ([`kernel/nanos/src/unix/exec.c:1378-1397`](https://github.com/joshuarli/bctl/blob/7dc3f621aa5a9ac1aae39469c75f9f5a563dd7d0/kernel/nanos/src/unix/exec.c#L1378-L1397)). | Fixture output with no loader in the image |
| E-G1 | Can headless r2 render without graphics DSOs? | Run the intact r2, remove EGL/GLES and gallium, then also remove the Vulkan loader and SwiftShader. Check page content, WebGL and the screenshot over CDP with `--use-gl=angle --use-angle=swiftshader-webgl`. | **CDP passed.** Run `sh graphics.sh "$archive" "$PWD/graphics-verified"`. All three variants produced the same 320×180 PNG (`f871902f2e910783d837502e6ab6f0a4a5cb491b182ac38bba362a6f1903354e`) and reported `gpu_compositing=disabled_software`. WebGL reported SwiftShader with EGL/GLES and gallium removed, then failed to create a context after both Vulkan DSOs were removed. Each GPU PID stayed stable at `Seccomp: 2` for three samples. `Browser.close` exited 0 with no process-group survivors. Onefile remains a product gate. |
| E-G2 | Does SwiftShader link as ANGLE's Vulkan? | First `gn desc` on `headless_shell` for its dependency graph, then the S3 build | `swiftshader_libvulkan_static` in the graph, no unresolved Vulkan symbol, and a WebGL fixture whose unmasked renderer names SwiftShader with `libvk_swiftshader.so` and `vk_swiftshader_icd.json` absent |
| E-G4 | Which SwiftShader mode should the headed product pass? | Run the amd64 r2, which ships SwiftShader, in the Sway fixture ([Linux](linux.md)) twice: with `--use-angle=swiftshader-webgl` and with `--use-angle=swiftshader`. Compare `SystemInfo.getInfo` feature status, the bctl page suite's rendering and frame time, and GPU process `Seccomp: 2`. No build. | Picks the switch the product passes |
| E-NSS-1 | What else assumes NSS on Linux? | In `headless-static`, `gn gen` with `use_nss_*=false`, then compile `//net`, `//services/cert_verifier` and `//content/browser`. Repeat for `//chrome/browser/net` in S4. | Only the two patched files fail before the patches, and `gn desc` lists no NSS, NSPR or SMIME library |
| E-NSS-2 | Does TLS behave as designed? | A self-signed loopback origin, a public origin reachable from Cloud setup egress, a `CACertificates` root (headed), and a server that requests a client certificate | Rejected with `ERR_CERT_AUTHORITY_INVALID`, trusted, trusted, and handshake without a client certificate |
| E-CR-1 | Does a static client's minidump name its module? | Run the packaged handler against the two fixture clients, then use CDP `Page.crash` in the headed build after the fix | **Gap reproduced.** Run the Crashpad commands below. The dynamic dump had three modules and matched the fixture build ID `e3678c9803738bc1178e4115745f7ec5073a8b57`. The static dump was valid and had zero modules, omitting fixture build ID `d7c79f6d69ada1939c792b764938f1fabdbe3bd8`. The headed gate requires `chrome` and its matching build ID. |
| E-HS-1 | Does `headless_shell` build with the Hydrogen patch set? | `gn gen`, `ninja -n headless_shell` and `gn desc out/headless-static //headless:headless_shell libs --all` | A finite step count, no new patch, and every listed library has a pinned static archive |

#### Reproduce the Threadripper results

Use the [tracked fixtures](../tests/probes/static-design/linux) on amd64
Threadripper. Copy them and `scripts/browser_test_support.py` from the
checkout into `/home/josh/repos/chromium-build/.work/tmp/static-design`.
The commands use the existing `ungoogled-chromium-builder:156.0.8078.79-amd64`
image (Clang 24.0.0git, LLVM revision `20e97c4b113b79586c29ac57738548939a34d22e`)
and the [policy-pinned musl sysroot](#policy-pinned-toolchain-proof).
Populate `sysroot/usr/lib` with its `libc.a`, `rcrt1.o`, `Scrt1.o`,
`crti.o`, `crtn.o` and empty compatibility archives. Extract only
`usr/include` from the SHA-256-verified `musl-dev-1.2.6-r3.apk` and
`linux-headers-7.0.0-r1.apk` in [the package lock](../config/packages.amd64.lock).
The dynamic controls use Threadripper's musl interpreter copied into the
sysroot as `libc.so` (SHA-256
`3e3faba193b77394b1b96006eea5e4769673bb7a35deaabc84f81f6c26b94d25`).

Start the remote shell with the shared build-slot lock and eight-CPU affinity.

```sh
ssh threadripper '/usr/bin/flock /tmp/stuff-build-slot-4.lock /usr/bin/taskset -c 0-7 /bin/sh'
```

In that shell, build only the fixtures. The linker traces identify the
pinned `rcrt1.o` and `libc.a`. All four static ELFs were PIEs without
`PT_INTERP` or `DT_NEEDED`.

```sh
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd /home/josh/repos/chromium-build/.work/tmp/static-design
export TMPDIR="$PWD"
cp /lib/ld-musl-x86_64.so.1 sysroot/usr/lib/libc.so
uid=$(id -u)
gid=$(id -g)
docker run --rm --network=none --cpuset-cpus=0-7 --user "$uid:$gid" \
  -v "$PWD:$PWD" -w "$PWD" --entrypoint /bin/sh \
  ungoogled-chromium-builder:156.0.8078.79-amd64 "$PWD/link.sh"
for probe in relro allocator sandbox crashpad; do
  readelf -W -hlnd "$probe-static"
done
```

Run E0, E-RT-1 and E-RT-2 with the commands in the table. For E-G1, set
`archive` to the absolute path of the amd64 r2 archive. The graphics script
verifies the digest and uses a writable scratch copy, with host graphics
DSOs masked inside a private mount namespace. It runs Chromium as UID 65534
with the normal browser sandbox switches in a loopback-only network namespace.
The GPU samples cover three seconds of the fixture.

For E-CR-1, use that extracted r2 handler (SHA-256
`f14467afddfa5856911b82b600e41c5f46627cefba9286c337b1d4ce968e4cf8`).
Each fixture signals itself and lets its own handler child collect a local
dump. The handler log for the static client included a `pread64` I/O error as it attempted
to read the missing loader rendezvous. The dump itself was written.

```sh
r2="$PWD/graphics-verified/chromium-156.0.8078.79-r2-linux-x86_64-musl"
mkdir "$PWD/dumps-verified"
doas chown 65534:65534 "$PWD/dumps-verified"
for link in dynamic static; do
  doas unshare --net --pid --fork --mount-proc /bin/setpriv \
    --reuid 65534 --regid 65534 --clear-groups /usr/bin/env -i \
    HOME="$PWD/dumps-verified" LD_LIBRARY_PATH="$r2/lib" /usr/bin/timeout 15 \
    "$PWD/crashpad-$link" "$r2/chrome_crashpad_handler" "$PWD/dumps-verified/$link"
  readelf -n "crashpad-$link"
done
doas /bin/setpriv --reuid 65534 --regid 65534 --clear-groups /bin/sh -c '
  /usr/bin/python3 -B minidump_modules.py dumps-verified/dynamic/pending/*.dmp dumps-verified/static/pending/*.dmp
'
```

### Slice order

| Slice | Target and change | Gate | Expected rebuild cost |
| --- | --- | --- | --- |
| S0 | Fixtures and probes: E0, E-RT-1, E-RT-2, E-BC-1, E-G1, E-G4 | Each experiment's pass condition | Seconds to minutes, with no Chromium build |
| S1 | Helpers (other lane): `chrome_sandbox` and the Crashpad handler | [Helpers-first preflight](#helpers-first-preflight) | Minutes once the tree is prepared |
| S2 | **First checkpoint.** Static `headless_shell` with `use_nss_*=false`, the trust-store patch, static expat, the llvmpipe patch dropped and the static executable configuration. SwiftShader is not yet linked, so WebGL is unavailable. | `verify-static-elf --trace` passes with no `PT_INTERP` or `DT_NEEDED`. The executable starts in a runtime with no musl loader or host libc. The sandbox proof above passes. `/json/version` answers, a loopback page evaluates, Onefile captures byte-identical images, and `Browser.close` exits 0 with no survivors. | Warm `headless-release` objects: `headless_shell`-only objects, the consumers of the changed buildflag headers and a relink, tens of minutes. Cold: one non-official compile, about two hours. |
| S3 | SwiftShader linked through ANGLE in `headless_shell` (E-G2) | S2 gates plus SwiftShader WebGL, GPU process `Seccomp: 2`, and no shared-object opens in an `openat` trace | SwiftShader and ANGLE Vulkan objects plus a relink, roughly 10 to 30 minutes |
| S4 | Headed static `chrome` for bctl: pure branch on amd64, `use_wayland_gbm=false`, static `libffi_pic.a` and `libxkbcommon.a`, both NSS patches, the Crashpad patch, and the E-G4 compositing choice | S3 gates, the Sway fixture checks (window, rendering, sandbox, shutdown), keyboard input, E-CR-1, E-NSS-2, and bctl's Reactor browser suite | One non-official compile, since the global defines change, then incremental |
| S5 | Consumer pins: the extensions R0 setup check and R3 capture in Cloud on the S3 archive, and bctl's image on the S4 archive | The consumers' own gates | None |
| S6 | Final qualification: one official ThinLTO and PGO build per product | All gates on the official bytes, with executed link traces and archive-bound receipts | One full official build per product |

S2 is the first measurable checkpoint: a static executable that passes the
fleet verifier and captures a page under the normal sandbox. Linux arm64
Hydrogen follows S4 with the same arguments when its lane resumes. Helium
follows the Chromium decisions only if it still ships after CHB-21.

**Consumer impact.** `headless_shell` answers `/json/version` as
`HeadlessChrome/156.0.8078.79`
(`headless/lib/browser/headless_browser_impl.cc:67,93`). It writes
`DevToolsActivePort` under `--user-data-dir`
(`headless/lib/browser/headless_devtools.cc:142`), which the extensions
launcher reads. It has no `//chrome` layer: no native adblock, extensions or
preferences. Owner decision, 2026-12-12: Cloud pins `headless_shell` from
S2/S3 and accepts the `HeadlessChrome/` identity. The extensions research
capture drives Onefile over CDP (`onefile-cli` and `research-acquire`), so it
needs no `//chrome` layer. Suites that load the extension with
`--load-extension` wait for S4's `chrome --headless`.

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

## Helpers-first preflight

| Prepared GN label | Chromium output | Helium output |
| --- | --- | --- |
| `//sandbox/linux:chrome_sandbox` | `chrome_sandbox` | `chrome_sandbox` |
| `//components/crash/core/app:chrome_crashpad_handler` | `chrome_crashpad_handler` | `helium_crashpad_handler` |

The pinned Helium Linux
[`rename-chrome-binary.patch`](https://github.com/imputnet/helium-linux/blob/83027a19267e526f08e25a3af1a30b45ee7e3e2e/patches/helium/linux/rename-chrome-binary.patch)
sets the Crashpad target's `output_name` and updates its invocation path.
Both products retain the same GN label. The sandbox is a C-source executable
with its own Ninja target. Crashpad is a C++ executable with dependencies on
its Chromium main and `//third_party/crashpad/crashpad/handler`. The fixture
C++ libraries establish the static link mechanism. The actual handler still
needs its prepared Chromium in-tree C++ and third-party link closure verified.

1. In a separate prepared amd64 desktop output directory, add a private
   executable link config to the two labels only. Supply `-static-pie` and
   the pinned target CRT/archive search paths to those links. Keep the
   existing global `LDFLAGS` and C++ runtime selection. Capture `gn desc OUT
   LABEL outputs` and `gn desc OUT LABEL ldflags --blame` before and after.
   Run `ninja -C OUT -t commands OUTPUT` and `ninja -C OUT -n OUTPUT` for each
   resolved executable. The browser's own link line, shared-module links and
   host-tool links must match the control. Review whether the handler's
   closure requires any library beyond the verified static archives before
   allowing an actual target link.
2. On the maintained builder, compile only the two named Ninja outputs
   after Gate D. The existing `build-target` phase takes `chrome_sandbox` and
   the product-specific Crashpad output from the table. Pass output names
   for a fresh directory because the current label resolver expects the file
   to exist. Capture actual linker `--trace` output and maps per helper, and
   retain the final response files with `ninja -d keeprsp`. Use the product's
   actual compiler-rt and `rcrt1.o`/`libc.a`, and compare the bytes and
   provenance of the unchanged browser and modules to the control package.
3. The desktop stage requires both helper paths and preserves `chrome_sandbox`
   at mode `4755`. The package records each file's digest and intended mode.
   Existing archive verification checks re-extracted file hashes and the ELF
   closure. Existing install validation checks the manifest inventory and
   closure. Both accept an architecture-matching musl interpreter, so neither
   proves static helpers. Run the opt-in preflight below on the desktop archive,
   with one explicit helper path and its own executed trace per invocation of
   `verify-static-elf --trace`. Also require each
   helper's expected machine, manifest digest equality to the linked output,
   and archive-header mode equality to the control. Read the tar mode before
   safe extraction masks special permission bits. Retain the existing browser
   audit and acceptance receipt. The helper-only preflight is separate evidence
   for an intermediate package that still has a dynamic browser.
4. Use an already provisioned owner test host for existing sandbox and Crashpad
   behavior. Confirm the real sandbox helper and handler from the candidate
   package retain their existing invocation and modes. Record the normal
   namespace/seccomp proof, a local Crashpad minidump from a disposable
   process, and clean process-tree shutdown. Compare against the current
   dynamic control. The later browser migration still has to resolve the
   native module conflicts described above.

### Verify a helper-only candidate

```sh
python3 scripts/qualify-package.py --archive "$candidate_archive" \
  --verify-static-helpers "$builder_evidence/provenance.json" \
  --helper-architecture amd64 --helper-source-revision "$producer_revision" \
  --static-elf-verifier "$pinned_stuff_checkout/docker/musl/verify-static-elf"
```

Use the Stuff policy revision and image pinned above. Supply the full expected
producer Git revision independently of the evidence file. The trusted builder
supplies the executed LLD traces outside the archive as `<helper>.link` files
beside the evidence JSON. That JSON uses `schema: 1`, `source_revision`,
`product`, `architecture`, `musl_image` (the digest-qualified image reference),
and `clang_sha256` (the producer lock's Clang archive digest). Its `helpers`
object maps the two output names from the table to records with `sha256` for
the linked helper bytes and `trace_sha256` for the trace bytes. Keep any
stripping in the trusted builder pipeline and record the digest of the final
packaged helper there. The check binds the supplied evidence to the archive and
the expected source and pins. The builder remains the trust source for which
commands and inputs actually produced those bytes.

The command checks the archive checksum and reads only the manifest and the
two bounded helper members into temporary files. It checks the recorded size,
hash and archive-header mode, then uses the existing ELF reader for machine
and executable kind and the pinned Stuff verifier for static ELF and linker
trace checks. A mode mismatch rejects the archive as supplied. This mode
verifies helper artifacts without installing the package, running its binaries
or issuing a browser acceptance receipt. Ordinary `--report` qualification
continues through its existing checks.

The public dynamic r6 archive failed on `chrome_sandbox`'s interpreter. A
synthetic Chromium archive containing the policy-pinned C and C++ fixtures
passed with their actual executed traces. Missing helper or provenance, a
wrong machine, mode or source revision, and altered manifest, linked-byte
or trace digests all failed. Product helper links and native behavior proof
remain open.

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
