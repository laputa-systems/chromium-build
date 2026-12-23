# Native ad blocking

Both Chromium desktops block ads and trackers with Brave's `adblock` Rust
crate, compiled into the browser. There is no blocking extension. The code
comes from an experiment on the `adblock-rust` branch of `imputnet/helium`
(`88f7dda1`, 2026-10-10), so its source paths, its preference and its generated
names still say `helium`. Those names are part of the patched Chromium tree;
renaming the preference is part of CHB-9.

`enable_native_adblock = true` in the desktop profiles compiles it in. The
preference `helium.adblock.enabled` defaults to true and switches blocking off
for one profile.

## How it fits into Chromium

The patches are in `config/patches/`, applied in the order of `DESKTOP_PATCHES`
in `scripts/prepare-source-driver.py`.

| Patches | What they do |
| --- | --- |
| `adblock-rust-engine`, `adblock-buildflags` | A second Rust third-party workspace, `//third_party/rust/helium`, with its own `Cargo.toml` and `Cargo.lock` under `components/helium_adblock/rs/crates`, built by a patched `gnrt` and `build/rust/cargo_crate.gni` |
| `adblock-rust-gn` | The GN files `gnrt` generates for that workspace |
| `adblock-engine-bridge`, `adblock-core-api`, `adblock-engine-lifecycle`, `adblock-filter-sources`, `adblock-service*` | `components/helium_adblock`: the `cxx` bridge to the engine, engine lifecycle, filter sources and subscriptions |
| `adblock-bundled-filters` | Ships the pinned filter lists as resources |
| `adblock-chrome-runtime`, `adblock-chrome-network` | A per-profile service, and request blocking through a `URLLoaderFactory` proxy installed from `ChromeContentBrowserClient`. It runs in the browser process, so headless sessions are covered |
| `adblock-blink-cosmetic-filtering`, `adblock-native-cosmetic-css` | Cosmetic (element hiding) filtering in the renderer |
| `adblock-review-fixes` | Follow-up fixes, including the WebSocket wrapper beside the URL loader proxy |
| `adblock-offline-desktop` | Only the bundled lists are used, and `Refresh` does nothing. A fresh profile makes no request to Helium's hosts |
| `adblock-prebuilt-engine` | `chromium-desktop-release` only: the build compiles the lists, so a new profile does not parse them ([linux.md](linux.md#workstation-profile)) |

Every request whose match is not cached waits for an asynchronous call to the
engine's worker sequence before its loader starts
(`HeliumAdBlockService::MatchRequest` posts `AdBlockEngineWorker::MatchRequest`
and fills `match_cache_`). The engine's own matching is fast; the hop is the
cost.

## Generic hiding as one native stylesheet

The experiment created an isolated world in every frame to run
`cosmetic_filter.js`, which collected class and id names and asked the browser
which generic rules matched. An isolated world in a frame slows the page's own
DOM bindings. Variants measured in bctl Nanos sessions on Linux amd64, in
November 2026 on Chromium 156:

| Variant | What runs in the renderer | Speedometer 3.1 |
| --- | --- | --- |
| base | no blocker | 25.2–26.1 |
| N | isolated world in every frame (the experiment as ported) | 21.5–22.9 |
| C2 | page hide rules as a native user sheet; isolated world only for procedural rules | 23.8–25.0 |
| C4 | C2 plus every generic class and id rule in one shared sheet | 23.8–24.9 |

C4 ships, as `adblock-native-cosmetic-css.patch`. The engine builds the generic
sheet (30,045 selectors, about 1.2 MB of CSS, 28 ms on the default lists) when
it loads. Each renderer process requests it once by id, keeps one copy, and
inserts it into every document as a user stylesheet along with the page's own
hide rules. Blink indexes class and id selectors by hash, so matching stays
cheap. A page whose exceptions remove generic rules gets a filtered sheet in
its cosmetic resources instead. Generic elements are hidden at first paint; N
hid them only after its script's round trip. adblock-rust has no API that lists
its generic rules, so `adblock-crates/adblock-0.13.2.patch` adds
`Engine::generic_class_id_selectors()`.

Two costs remain: about 6 percent of Speedometer against no blocker, most
likely the proxy's asynchronous hop, and 160–180 MiB for the engine. The C4
rounds shared the host with other virtual machines, so the Speedometer figures
need a quiet rerun before anyone relies on them.

## Inputs and preparation

The engine is `adblock` 0.13.2 with `css-validation` and `full-regex-handling`.
Its lockfile resolves 77 packages: 36 are crates Chromium already vendors,
through `[patch.crates-io]` path overrides, and 41 come from crates.io. Those
41 crates and the `helium-filters` archive are `adblock_inputs` in
`config/inputs.lock`, downloaded only by `fetch` and checked by size and SHA-512.

In `prepare`, `scripts/setup-adblock.py vendor` checks each crate against the
workspace `Cargo.lock`, extracts it into
`third_party/rust/helium/chromium_crates_io/vendor/<name>-<epoch>`, applies the
crate patches, and unpacks the filter lists into `third_party/adblock_filters`,
with no network and no cargo. The workstation profile then removes the lists
`config/filter-lists.json` excludes.

The generated GN files are committed as `adblock-rust-gn.patch`, as Chromium
commits its own, because the builder cannot run `gnrt`: Chromium's x86-64 Rust
toolchain ships a glibc `cargo` that needs `libcurl-gnutls`, and the pruned
tree lacks `gnrt`'s own dependencies. When the crate set changes, regenerate
the patch with `setup-adblock.py generate` on a prepared tree, given a working
musl `cargo` (mounted over `third_party/rust-toolchain/bin/cargo`) and a
`gnrt` binary built from that tree's `tools/crates/gnrt`. Every crate the
workspace takes from Chromium must have the version Chromium vendors: after a
move to a newer Chromium, update the `[patch.crates-io]` paths whose epoch
changed and the versions in the workspace `Cargo.lock`. Chromium builds the
ICU data crates as one target, `//third_party/rust/icu4x_data`, so they get no
target here. `adblock` asks for `base64` 0.22 and Chromium vendors 0.23, whose
API it can use unchanged; the crate patch raises the requirement.

## Licences

`adblock` is MPL-2.0 and the patches from Helium are GPL-3.0. The workstation
archive carries [notices for both](linux.md#licences-and-source); the appliance
archive does not yet.

## Gaps

CHB-9 tracks these:

- Requests from `about:blank` and `data:` documents are not filtered.
- WebTransport is not intercepted, and there is no CNAME uncloaking.
- No tests cover nested frames, workers, redirects, scriptlets or dynamic
  element hiding.
