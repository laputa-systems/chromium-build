# Linux musl builds

The Linux backend builds headless Chromium and two Chromium desktops in an
Alpine container on the native host architecture. Headless Chromium is
amd64-only. The two desktop profiles accept linux/amd64 and linux/arm64.
The arm64 Workstation profile produces local candidates. Chromium source and Ninja output use Docker
named volumes. The `image` and `fetch` phases acquire inputs. Later browser
build phases run offline.

`image --jobs N` limits parallel compilation of the pure arm64 runtime
libraries. Without `--jobs`, that image stage uses the container's CPU count.

## Inputs and profiles

The pinned Chromium revision, tool archives, and digests are in
[`config/inputs.lock`](../config/inputs.lock) and
[`config/packages.amd64.lock`](../config/packages.amd64.lock). The
`headless-debug` and `headless-release` profiles differ in debug checks.
Chromium's compiler runs against a pinned glibc runtime in the image and targets
`x86_64-unknown-linux-musl`. Staged Chrome must use the musl loader and must not
directly require glibc, libstdc++, or libgcc. Chromium's in-tree libc++ provides
the C++ runtime. The audited FFmpeg runtime closure is the only bundled GNU
runtime exception.

### Builder packages

`config/packages.amd64.lock` (headless) and
`config/packages.wayland.{amd64,arm64}.lock` (both desktops) record
the dependency closures for their digest-pinned Alpine 3.24.2 images.
Each lock includes the URL, byte count, and hashes for the exact APKs
needed beyond its base image.

`chromium-build image` verifies those archives in its worktree
cache and passes them to the Docker build. The installation
runs with networking disabled and an empty APK repository list.
The installed package manifest must match the owning lock. Alpine keeps
only the newest revision of a package, so every locked APK is also an asset
of this repository's `alpine-apks-v<series>` release, named
`<arch>-<package>.apk`. A fetch tries the locked URL, then that release,
then the dl-4 and dl-5 mirrors, and accepts only the locked size and
SHA-512. After refreshing a lock, upload its new archives while upstream
still serves them: `scripts/mirror-builder-apks.py .work/tmp/apks`.

To refresh the closure, run the container resolve and rewrite every builder
lock from the same base digest `chromium-build image` uses:
`python3 scripts/relock_apks.py config/*packages*.lock`. It installs each
lock's world on an Alpine base, keeps the archives a lock already holds, and
downloads and hashes the rest. A host without a working container engine runs
`--save-capture FILE` where one exists (the container half only), then
`--capture FILE` on the host. Verify an isolated offline install with
`python3 scripts/lockcheck.py packages`, regenerate `sources.lock.json` with
`python3 scripts/sources_lock.py write --fetch`, and upload the new archives
with `scripts/mirror-builder-apks.py`.

## Build and acceptance

Run phases in order. `build` requires Gate D to have passed for the same
profile.

```sh
./chromium-build --arch amd64 --profile headless-debug image
./chromium-build --arch amd64 --profile headless-debug fetch
./chromium-build --arch amd64 --profile headless-debug prepare
./chromium-build --arch amd64 --profile headless-debug poc
./chromium-build --arch amd64 --profile headless-debug build
./chromium-build --arch amd64 --profile headless-debug test-fast
./chromium-build --arch amd64 --profile headless-debug test
./chromium-build --arch amd64 --profile headless-debug stage-runtime
./chromium-build --arch amd64 --profile headless-debug test-staged
```

Gate A checks direct cache reuse for C and C++ objects. Gate F checks the
target-scoped compiler and link commands; its separate oracle is described in
[Gate F oracle](gate-f-oracle.md). Linux GN uses `/usr/bin/ccache` for compile
commands and does not wrap link commands.

### Desktop Rust toolchain

The desktops use Chromium's pinned Rust 1.100 toolchain and Crubit instead of the
Alpine Rust packages. The target standard library and Crubit bindings are
compiled in-tree for the musl target. Alpine Rust, Cargo, rust-src, and
rustfmt are not part of the desktop package world. The toolchain must sit at
`third_party/rust-toolchain`: Chromium disables Crubit, which Blink's fonts
need, when `rust_sysroot_absolute` points elsewhere.

On linux/arm64 the toolchain is native aarch64 musl, and the builder carries no
glibc, libgcc, or libstdc++ for it. Chromium publishes its Rust toolchain only
for x86_64 glibc hosts, so `scripts/build-rust-toolchain.sh` rebuilds the same
pinned Rust, Crubit, and bindgen revisions on an aarch64 musl host against
llvm-prebuilt-musl's GCC-free LLVM and its `-dev` package. Its `profiler_builtins`
links LLVM 23.1.5's compiler-rt profile runtime, built by the same clang, because
Chromium's host standard library copy expects that crate. The archive also
carries a native `clang-format` from the same LLVM release, which Crubit runs on
the headers it generates. rustc, clang, and
lld then share LLVM 23.1.5. The resulting archive is the `rust_toolchain` entry
under `architecture_inputs.arm64` in `config/inputs.lock`. `fetch`
verifies its size and SHA-512 like any other input. `prepare` checks that
`tools/rust/update_rust.py` pins the same Rust revision and that the archive's
`VERSION` matches the toolchain Chromium pins. It then replaces
`third_party/rust-toolchain` with the archive and requires the installed
`rustc -vV` to report the locked commit, the `aarch64-unknown-linux-musl` host,
and the locked LLVM version. Host build tools, proc macros, and the browser
all link with the same musl clang.

The Linux overlay is an x86_64 tree, so `prepare` on arm64 also deletes every
ELF file built for another architecture and the unused Debian glibc sysroots.
Anything that would have needed emulation then fails as a missing file. The
host tools the arm64 build does run are native: Alpine's `node` at Chromium's
`node-linux-x64` path, the toolchain archive's `clang-format` at
`buildtools/linux64-format/clang-format`, and two npm arm64 binaries pinned in
the lock: `@typescript/typescript-linux-arm64` as `typescript_native` and
`@esbuild/linux-arm64` (the DevTools inspector overlay bundler) as
`esbuild_native`. `prepare` installs each over Chromium's x86_64 path only if
Chromium pins the same version and the binary is aarch64 and reports it. Gate A fails if an arm64 builder has a glibc
loader, a `*-linux-gnu` library directory, `/opt/chromium-glibc`, or a
`RUST_HOST_LINKER`.

Chromium's licence collector runs `buildtools/linux64/gn` to enumerate
dependencies of `//chrome:chrome`. On arm64, `prepare` links that path to
the same native `/usr/bin/gn` used for generation. A missing link can
break packaging even after the browser links successfully.

To produce a new archive after a Chromium Rust roll, run
`scripts/build-rust-toolchain.sh <prepared-src> <llvm-prefix> <out-dir>` in an
arm64 Alpine container with network access. `<llvm-prefix>` is the compiler
package with its `-dev` package extracted over it. Publish the archive and pin
its URL, size, SHA-512, and Rust revision in the lock.

On amd64 the toolchain is still Chromium's downloaded x86_64 glibc build.
Its host tools, build scripts, and procedural macros are glibc host binaries.
They link against the Debian runtime copied into the amd64 image through
`/opt/chromium-glibc` and `scripts/rust-host-linker`. The browser and every
shipped shared object target musl on both architectures.

The desktop Wayland fixture owns a headless Sway session with the pixman
renderer. Workstation and the amd64 appliance select Mesa llvmpipe.
The arm64 appliance uses
Chromium's in-tree ANGLE/SwiftShader, so the reported WebGL vendor and renderer
are SwiftShader's. `scripts/desktop_wayland.py --check-fixture` proves output,
clipboard, and screenshot ownership without a GPU device, XWayland, or the host
session.

`stage-runtime` audits Chrome's ELF interpreter and direct dependencies.
`package` collects Chrome, its runtime libraries, font configuration, and
fonts under `/work/package/<profile>`. `install` verifies that package and
copies it to the host prefix. `make release-linux` runs the resumable
headless-release path through installation.
`make build TARGET=x86_64-unknown-linux-musl` is `make release-linux`, and
`make verify TARGET=x86_64-unknown-linux-musl` runs `test-staged`. Pass
`NINJA_TARGET` to `make build-target`.

## Chromium desktop package

The `chromium-wayland-release` desktop profile produces a
`chromium-<version>-r<revision>-linux-<arch>-musl.tar.xz` archive. Qualify it
with `scripts/qualify-package.py` using its Chromium browser report; a host
headless report can be supplied with `--host-headless-report` after running
`desktop_test_fast.py --headless-only`. Archive installation
verifies the acceptance and manifest identities, installs under
`~/.local/opt/chromium-wayland-release`, and links `~/.local/bin/chromium`.
Use `./chromium-build --product chromium --profile chromium-wayland-release install`
to install the qualified builder archive or pass `--archive` for a local one.

The product is called Hydrogen in prose. Its id stays `chromium`, its
executable stays `chrome`, and it keeps Chromium's branding. It is upstream
Chromium with the ungoogled-chromium series, which removes background Google
services, field trials, and component and variations fetches, and the local
patches in `config/patches/`.

### Appliance profile

`chromium-wayland-release` is the browser of bctl's guests. It builds without
printing (which also removes `Page.printToPDF`), the PDF viewer, ALSA, VA-API,
the Screen AI service, background mode, native notifications and the DevTools
frontend; raw CDP is unaffected. Packaging keeps only the en-US UI locale.
Spellcheck is derived from `use_blink` and cannot be removed through GN, and
`optimize_webui` stays off until its minifier toolchain is qualified on arm64
musl. VA-API returns with one GN flag if a guest ever exposes a hardware video
decoder. GPU acceleration in the guest would come through virtio-gpu, not
VA-API.

### Workstation profile

`chromium-desktop-release` is the everyday-browser profile. Its archive is
`chromium-desktop-<version>-r<revision>-linux-<arch>-musl.tar.xz`.
Only `x86_64` has a qualified release. For an `aarch64` candidate on a native
Linux arm64 Docker host, use `./chromium-build --arch arm64 --profile chromium-desktop-release`
for every phase below, including `static-helpers`. Use `--helper-architecture arm64`
when verifying its link evidence. The arm64 builder lock includes ALSA headers
for Workstation. The appliance keeps ALSA disabled.

To exercise the Workstation build on a native arm64 Docker engine, use
the same image and work volume throughout. Run these commands after
fetching the locked inputs.

```sh
set -e
for phase in image ensure-source gate-a gate-b gate-c gate-d gate-e gate-f static-helpers; do
    ./chromium-build --arch arm64 --profile chromium-desktop-release --jobs 4 "$phase"
done
for target in libminigbm.so phony/ui/gfx/linux/gbm obj/media/audio/audio/alsa_output.o; do
    ./chromium-build --arch arm64 --profile chromium-desktop-release --jobs 4 build-target "$target"
done
```

The targeted builds exercise the GBM and ALSA paths omitted by the arm64
appliance. Gate F audits the generated build graph. Repeat the audit on
the complete browser build before evaluating the archive. Verify the
helper's runtime sandbox behavior separately.

On arm64 Workstation, Chromium builds minigbm with its in-tree libdrm.
The builder compiles ALSA and eudev from the source archives in the
Workstation notices. It also builds shared libffi and uses Workstation's
expat and libffi versions from `workstation_runtime_sources.arm64`.
The rest of the C libraries use the appliance source pins. The package
records source versions for these builds and checks that they match the
development headers.

After the targeted builds, exercise the real minigbm, static sandbox and
shared library set in a disposable container. Use the image and volume
from the preceding commands. The probe stages the libraries, audits
their ELF dependencies and runs a small client under the musl loader
in a chroot with no system libraries. The chroot includes the system
XKB data. The client must compile a default keymap there. Installing
libxkbcommon with a temporary prefix made Sway fail to resolve
`types/complete` when the virtual keyboard connected. Build with a
`/usr` prefix and stage with Meson's `--destdir` to keep that lookup
independent of the build directory.

```sh
docker run --rm --network=none -v "$CHROMIUM_WORK_VOLUME:/work:ro" \
    "$CHROMIUM_BUILDER_IMAGE" python3 /opt/chromium-build/tests/probes/arm64-workstation.py
```

The [arm64 purity check](desktop-acceptance.md) on the full archive and
the Workstation browser tests remain required. This probe does not exercise
the browser, GPU, audio device or sandbox behavior.

Complete the native build and rerun the graph audit. Separate the browser
checks so that `test-staged` cannot overwrite the first report before
you collect it.

```sh
set -e
for phase in build gate-f test-fast stage-runtime test-staged package; do
    ./chromium-build --arch arm64 --profile chromium-desktop-release --jobs 5 "$phase"
    if [ "$phase" = test-fast ] || [ "$phase" = test-staged ]; then
        docker run --rm --network=none -v "$CHROMIUM_WORK_VOLUME:/work:ro" \
            "$CHROMIUM_BUILDER_IMAGE" cat /work/test-output/chromium-desktop-release/test-fast.json > "$phase.json"
    fi
done
```

The test user needs working user namespaces. On Ubuntu VMs where
AppArmor logs a denial for `chrome` under `unprivileged_userns`, the
distribution's existing `chrome` profile grants the required user
namespace permission. On a VM with that profile loaded, run the two
browser commands individually with the environment assignment
`CHROMIUM_CONTAINER_LIMITS="${CHROMIUM_CONTAINER_LIMITS:-} --security-opt apparmor=chrome"`
before `./chromium-build`. Keep the kernel policy and Chromium sandbox
enabled. Verify nested PID namespaces, seccomp and NoNewPrivs in the
headless report. Follow [package qualification](#qualify-and-install)
with the staged report, then test the verified extraction with the same
desktop profile and qualify the archive with that report.

The profile file imports `chromium-wayland-release.gn` and lists only what it
changes; `scripts/generate-gn-args.py` flattens the two, and
`scripts/verify-gn-args.py` checks the result against the appliance contract
plus those changes. An argument that belongs to both desktops goes in the
appliance file.

| Changed | Effect |
| --- | --- |
| `use_alsa=true` | Audio output and capture through `libasound`. The host supplies `/usr/share/alsa`. |
| `enable_pdf=true` | The PDF viewer. |
| `desktop-no-devtools-frontend.patch` is not applied | The DevTools frontend. This is why the profile has its own source tree, image and work volume. |
| `use_glib=false`, `use_gio=false` | No GLib, GIO, ATK, AT-SPI or D-Bus library. **Screen readers cannot read this browser.** GSettings proxy settings are not read. |
| `angle_enable_vulkan_validation_layers=false`, `dawn_enable_vulkan_validation_layers=false` | The 27 MB Khronos validation layer is not built or shipped. |
| `desktop-views-omnibox-popup.patch` | Address bar suggestions use the Views popup. The WebUI popups load in a hidden renderer at every start. |
| `adblock-prebuilt-engine.patch` | The build compiles the bundled filter lists, so a new profile does not parse them at its first start. |

The prebuilt ad-block engine is `resources/helium_adblock/engine`, 16 MB, in
the format of a profile's own cached engine. The browser uses it only if its
engine version, its format version, the fingerprint of the enabled lists and
the SHA-256 of its bytes all match; otherwise it parses the lists and caches
the result in the profile. `desktop_test_fast.py` runs a packaged browser with
a damaged and a stale engine to check that. Turning a list on or off changes
the fingerprint, so that profile compiles its own engine.

`config/filter-lists.json` decides which filter lists this profile carries. It
holds the allowed licences, the licence and texts of each list, and the lists
left out with the reason. `prepare` removes the excluded lists from the files,
the catalog and the manifest, so the settings page does not offer them, and
stops on a list with no entry, a licence that is not allowed, or a list header
that no longer states its recorded licence. One excluded list, Peter Lowe's,
is on by default upstream. It is in hosts-file format, which the engine
ignores, so leaving it out does not change what is blocked. The appliance profile does not
apply this policy and still carries every list in the bundle.

Three things stay off until someone needs them:

| Feature | Library cost |
| --- | --- |
| VA-API decode | `libva` and `libva-drm` (208 KB) and `libdrm` (88 KB), plus a driver on the host |
| Printing | None for print to PDF. Printing to CUPS adds `libcups` and 12 libraries it needs, mainly GnuTLS and libunistring (7.8 MB) |
| Native notifications | `libdbus` (297 KB), a session bus and a notification daemon |

#### Licences and source

`package` adds these to the workstation archive, and `release_notices.py`
stops it when one cannot be completed:

- `licenses/`: the licence texts of every component. `licenses/chromium/credits.html`
  is byte for byte the page at `chrome://credits`. That page covers Chromium's
  third-party code but not Chromium's licence file, the ad blocker's crates,
  the filter lists, the Rust standard library, musl or the bundled Alpine
  libraries and fonts, so those have their own texts.
- `NOTICES.txt`: each component's version, licence, files, texts and source.
- `CORRESPONDING-SOURCE.txt`: this repository's commit, the source URLs with
  checksums, and the applied patches.
- `chromium-desktop.spdx.json`: an SPDX 2.3 SBOM of the archive's files.

It also writes `chromium-desktop-<version>-r<revision>-linux-x86_64-musl.source.tar.xz`,
which must be published beside the archive. It holds this repository, the
applied patches, the patch sources, the crates, the filter lists as built in,
and the source and Alpine recipe of the ALSA, eudev, NSPR and NSS libraries.
Chromium's own source is named by URL and checksum only.

`config/workstation-notices.json` lists the components and which files each
one accounts for. A bundled file no component claims, an Alpine package whose
version differs from the package lock, or a component without a text stops
packaging, so an upgrade has to review them. `config/licenses` holds the texts
that no build input carries, copied from the places `sources.json` names.
Packaging needs a clean checkout, and an image built from it, because the
archive names the commit.

`stage-runtime` strips the browser, the Crashpad handler and Chromium's own
libraries, and `package` writes their symbols to
`chromium-desktop-<version>-r<revision>-linux-x86_64-musl.symbols.tar.xz`
beside the archive. The package manifest records that file's SHA-256 under
`symbols`. `chrome_sandbox` is not stripped, because its static-link evidence
pins its bytes. To read a crash address, put `chrome.debug` next to
`chrome`, where a debugger looks for it.

The browser still has no GTK, Qt, D-Bus or portal code, so it has no native
file chooser. A page's file input does nothing and Save As cancels; downloads
to the default directory work. CHB-41 tracks a replacement.

Workstation loads the host's Mesa `libEGL.so.1` and `libGLESv2.so.2`
by name. The manifest lists them under `system_graphics`. On amd64 the
browser also links the same Mesa build's `libgbm.so.1`, listed under
`host_requirements`. On arm64, `lib/libminigbm.so` lives on the browser's
RUNPATH. Staging, packaging and installation require every non-musl
ARM64 link dependency in the archive and reject GCC identification and
GNU runtime symbols.

What each remaining library is for:

| Library | Used by |
| --- | --- |
| `libnss3`, `libnssutil3`, `libsmime3`, `libnspr4`, `libplc4`, `libplds4` | Client certificates and the user's own certificate authorities. Chromium verifies servers with its built-in verifier and root store. |
| `libsoftokn3`, `libfreebl3`, `libfreeblpriv3`, `libnssckbi`, `libsqlite3` | Modules NSS loads by name to open the user's certificate database. |
| `libudev` | Finding security keys, gamepads, and WebUSB, WebHID, Web Serial and MIDI devices. |
| `libasound` | Audio. |
| `libxkbcommon` | Wayland keymaps. |
| `libffi` | Chromium's in-tree libwayland. |
| `libexpat` | Chromium's in-tree Fontconfig. |
| `libEGL.so`, `libGLESv2.so`, `libvulkan.so.1` | Chromium's own ANGLE and Vulkan loader. |
| `libvk_swiftshader.so` | Dawn's software adapter for WebGPU. |
| `libVkICD_mock_icd.so` | Nothing. ANGLE's build lists its test driver as a runtime file (CHB-18). |

`package` leaves the archive in the work volume. `qualify-package.py`
recognizes the archive by name and then also requires keyboard and pointer
input through the compositor, samples written to an ALSA device, a rendered
PDF, the DevTools Elements and Console panels, and a net log of a fresh
profile that names none of Helium's hosts. The harness also types an address
to check the suggestion popup, and fails if a browser UI page loads without
being opened. `test-fast` and `test-staged`
collect that evidence without a sound card or input device: the ALSA default
device is a capture file, and input comes from Sway's virtual keyboard and
pointer protocols. `chromium-build install` does not accept this profile; use
`scripts/install-runtime.py`.

`CHROMIUM_CONTAINER_LIMITS` adds `docker run` flags to every offline phase,
for a shared build host:

```sh
CHROMIUM_CONTAINER_LIMITS='--memory 12g --memory-swap 12g --cpus 24 --cpu-shares 128' \
  ./chromium-build --product chromium --profile chromium-desktop-release build --jobs 14
```

### Static setuid helper

The arm64 Workstation helper disables Clang's default configuration for
that link alone. Its target configuration otherwise inserts the compiler's
own musl startup objects and libc ahead of the selected sysroot. The
link trace must name the pinned sysroot for `rcrt1.o`, `crti.o`, `crtn.o`
and `libc.a`. Verify the packaged helper against that trace separately
from the browser report.

Use the [native Workstation build](#workstation-profile) with
`--profile chromium-desktop-release`. Record the clean checkout's
`git rev-parse HEAD` before running `static-helpers` and pass it as
`--helper-source-revision` when verifying the package.

#### amd64 static setuid helper

For a prepared amd64 r2 appliance, apply the static helper patch and relink
the helper. Keep the existing r2 `chrome` and `chrome_crashpad_handler` in
the build output. `update-integration` appends patches to a prepared tree;
use ordinary `prepare` for a fresh tree.

```sh
./chromium-build --product chromium --profile chromium-wayland-release image --jobs 12
./chromium-build --product chromium --profile chromium-wayland-release update-integration
./chromium-build --product chromium --profile chromium-wayland-release gate-c
./chromium-build --product chromium --profile chromium-wayland-release gate-d
./chromium-build --product chromium --profile chromium-wayland-release static-helpers --jobs 12
./chromium-build --product chromium --profile chromium-wayland-release stage-runtime
./chromium-build --product chromium --profile chromium-wayland-release package
```

On an amd64 Linux test host, run the
[archive preflight](static-musl-linux.md#verify-a-helper-only-candidate) before
extracting the trusted candidate. For the native smoke gate use a host with
unprivileged user namespaces, a musl loader, GDB and a filesystem that honors
setuid. Run the browser as an ordinary user. Install a temporary root-owned
copy of the archive's validated `chrome_sandbox` at an administrator-controlled
test path and remove it after the run.

```sh
doas install -o root -g root -m 4755 "$extracted/chrome_sandbox" "$test_helper"
python3 scripts/verify-static-sandbox.py --package "$extracted" \
  --setuid-helper "$test_helper" --output "$evidence"
doas rm -- "$test_helper"
```

The smoke gate starts headless Chromium with its normal namespace selection,
then explicitly selects the setuid path for the second launch. It checks the
reported sandbox layers and live renderer isolation in both runs. The usual
browser qualification and acceptance receipt still apply.

## Desktop package mechanics

Both desktops share the staging, packaging, qualification and installation
described here. The packages ship no glibc, gcompat, static browser or sandbox
bypass, and need no X server, session bus or hardware GPU.

On the arm64 appliance the staged `lib/` directory contains only Chromium's own libraries
plus pure-musl builds of SQLite, expat, xkbcommon, zlib, libffi (static PIC),
NSS and NSPR. Their pinned sources are `runtime_sources.arm64` in
`config/inputs.lock`; the image builds them in a separate builder stage with
the image's llvm-prebuilt-musl clang and installs the shared objects in
`/usr/lib`, where `stage-runtime` reads them. FFmpeg, ANGLE and SwiftShader
are Chromium's in-tree builds. Mesa, the GCC-built Alpine libraries, libstdc++
and libgcc_s are not staged. The arm64 appliance disables glib, gio, udev,
system libffi and system minigbm, and enables ANGLE/SwiftShader, so udev-based
device hotplug is not compiled in.

The desktops compile in the Wayland and headless Ozone backends. Wayland is
the default; `--headless=new` or `--ozone-platform=headless` runs the browser
with no display server and the normal Linux sandbox. `test-fast` and
`test-staged` run that headless path first, with no `WAYLAND_DISPLAY` or
`DISPLAY`, and then the Wayland path. The headless run needs unprivileged user
namespaces. [Desktop acceptance](desktop-acceptance.md) lists the checks.

The build is optimized like an official one: `is_official_build=true`,
`dcheck_always_on=false`, `chrome_pgo_phase=2`, `use_thin_lto=true` and
`thin_lto_enable_optimizations=true`. Chromium's bundled Linux PGO profile is
selected from `chrome/build/pgo_profiles` through `chrome/build/linux.pgo.txt`,
so PGO needs no network fetch. With `use_dbus=false` and `use_gtk=false`,
native file choosers, GTK theming, native dialogs and native notifications are
gone, and external URI or file-manager launch falls back to `xdg-open` and
`xdg-email`.

```sh
./chromium-build --profile chromium-wayland-release image
./chromium-build --profile chromium-wayland-release fetch
./chromium-build --profile chromium-wayland-release prepare
./chromium-build --profile chromium-wayland-release poc
./chromium-build --profile chromium-wayland-release build
./chromium-build --profile chromium-wayland-release test-fast
./chromium-build --profile chromium-wayland-release static-helpers
./chromium-build --profile chromium-wayland-release stage-runtime
./chromium-build --profile chromium-wayland-release test-staged
./chromium-build --profile chromium-wayland-release package
```

`//chrome:chrome` does not build the `chrome_sandbox` data dependency. On
amd64 and on arm64 Workstation, run `static-helpers` before staging.
On the arm64 appliance, run
`build-target chrome_sandbox` instead.

`stage-runtime` takes the `//chrome:chrome` runtime dependency list from GN,
adds the upstream desktop packaging inputs, the en-US locale pack and V8
startup data, and closes the system libraries the browser still needs. On
the arm64 appliance it seeds only the pure NSS modules. Staging and packaging use the Alpine
`patchelf` package pinned in the builder's package lock to set `DT_RUNPATH`
before either manifest is written: `$ORIGIN/lib` on each executable at the
bundle root and on root-level shared objects that need bundled libraries, and
`$ORIGIN` on every ELF under `lib/`. The audit rejects glibc and absolute build
RPATHs, requires each ELF to carry exactly its expected `$ORIGIN` value, and
resolves every non-musl `DT_NEEDED` through those paths as if
`LD_LIBRARY_PATH` were unset. Chromium's prebuilt `llvm-libclang` is a glibc
binary, so `v8_use_metagen_instance_types=false` selects Torque's
instance-type generation.

`package` writes the relocatable bundle at `/work/package/<profile>` and the
candidate archive with its `.sha256` sidecar in `/work/artifacts`. It does not
publish or install it. The revision is `chromium.package_revision` in
`config/inputs.lock` for the appliance and the workstation's entry in
`scripts/linux_product.py`; it changes whenever the package changes for the
same Chromium version, so a new archive cannot be mistaken for an accepted one.
The launcher sets only `FONTCONFIG_FILE`, `FONTCONFIG_PATH` and, in the
appliance archive, `GBM_BACKENDS_PATH`; it does not set `LD_LIBRARY_PATH`.
The amd64 appliance bundle holds Mesa's GBM backend, `lib/gbm/dri_gbm.so`.
`libgbm` loads it by path, and without `GBM_BACKENDS_PATH` it would take the
host's `/usr/lib/gbm/dri_gbm.so`: one from another Mesa release has a different
private layout and crashes the GPU process.

### Repack without a rebuild

`package-runtime.py --repack` turns an existing appliance archive into the
next package revision without recompiling Chromium:

```sh
python3 scripts/package-runtime.py \
    --repack "$ARCHIVE" --revision "$REVISION" \
    --output "$PWD/.work/tmp/repacked" --artifacts "$PWD/.work/tmp"
```

An archive that lacks `lib/gbm/dri_gbm.so` also takes `--gbm-backend
dri_gbm.so`, the file from the `mesa` package that
`config/packages.wayland.amd64.lock` pins. The audit rejects a backend that
needs another Mesa's `libgallium`.

The repack verifies the source manifest and checksum sidecar, sets RUNPATHs and
preserves file modes including `chrome_sandbox` 4755, rewrites the launcher and
package manifest, and writes the new archive and its `.sha256` sidecar. It does
not write an acceptance sidecar; qualify the repacked archive with a browser
report before publishing or installing it.

### Qualify and install

After a passing browser report for an archive, bind the report to the archive
digest before installation:

```sh
python3 scripts/qualify-package.py --archive "$ARCHIVE" --report "$REPORT"
```

The resulting `.acceptance.json` sidecar is required by archive installation.
It names the archive digest, product, version, architecture, and the browser
checks that passed. Its `identities` record holds both names the build
answers to: the executable's `--version` and the `/json/version` `Browser`
(`Chrome/<version>`).

The container harness runs privileged. To record the headless path as an
ordinary user on a host with no display server, extract the archive and run
the headless checks there, then pass that report too:

```sh
python3 scripts/install-runtime.py --archive "$ARCHIVE" --verify-extract "$DIR"
python3 scripts/desktop_test_fast.py --headless-only --load-instances 3 --load-seconds 180 \
    --chrome "$DIR/chromium" --fixtures tests/fixtures \
    --inputs-lock config/inputs.lock --output "$HOST_OUT"
python3 scripts/qualify-package.py --archive "$ARCHIVE" --report "$REPORT" \
    --host-headless-report "$HOST_OUT/test-fast.json"
```

The load run keeps three headless browsers opening the loopback fixture page,
evaluating it, and closing the tab until the time runs out, while each browser
connection watches `Target.targetCrashed`. A crashed target, or a wait status
whose signal is `SIGSYS`, fails the run; musl sandbox gaps showed up exactly
that way, as renderers killed under load. The sidecar's `host_headless`
section then carries those checks and the load totals.

The offline installer needs only Python's standard library and the package,
checksum, and acceptance sidecar; it makes no Docker calls:

```sh
./chromium-build --profile chromium-wayland-release install --archive "$ARCHIVE"
./chromium-build --profile chromium-wayland-release install --rollback
```

The default installation prefix is `${HOME}/.local/opt/chromium-wayland-release`;
the launcher is `${HOME}/.local/bin/chromium`. The installer keeps versioned
slots and a `<prefix>.previous` symlink for rollback. It refuses unmanaged
prefixes, launchers, and archive links, and does not write through symlinks.

## Retired Helium packages

This repository built the Helium browser until 2026-12-23 (CHB-21), when its
last consumer had moved to Chromium. Its published archives stay
under the `helium-*` release tags, each with its checksum and acceptance
receipt. To rebuild one, check out the commit its tag names.
