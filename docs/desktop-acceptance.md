# Desktop acceptance

The acceptance contract for the two Chromium desktops,
`chromium-wayland-release` and `chromium-desktop-release`.
[Linux](linux.md#qualify-and-install) has the commands.

## Automated checks

`test-fast` and `test-staged` run `scripts/desktop_test_fast.py` in an owned
headless Sway session. On amd64 the browser renders with Mesa llvmpipe; on arm64
it uses Chromium's in-tree ANGLE/SwiftShader, and the GPU information reports
SwiftShader's vendor and renderer. `scripts/qualify-package.py` binds a passing
report to the archive digest, and archive installation requires that
`.acceptance.json` sidecar.

The run first starts the browser with
`--headless=new --remote-debugging-port=0 --user-data-dir=<dir> about:blank`
and no Wayland or X server, and then in the Sway session.

| Check | Pass condition |
| --- | --- |
| headless-devtools | the browser stays up and prints `DevTools listening on ws://…` |
| headless-identity | `/json/version` reports `Browser` as `Chrome/<version>` of the input lock, the same product as the headed browser |
| headless-user-agent | the web User-Agent names Chrome and no other product |
| headless-page | a page served over loopback HTTP loads and `Runtime.evaluate` returns the values its script computed |
| headless-sandbox-renderer | every live renderer has `NoNewPrivs=1`, `Seccomp=2`, and more than one `NSpid` field |
| headless-clean-exit | `Browser.close` exits the browser with status 0 and leaves no process in its group |
| product-identity | the executable and the CDP endpoint name the locked version |
| wayland-window | a native surface for the browser PID is mapped in the Sway tree, with the fixture pixels present |
| page-rendering | fixture JavaScript, computed style, viewport, and CDP screenshot dimensions match |
| sandbox-renderer | live renderers have `NoNewPrivs=1` and `Seccomp=2` |
| clean-shutdown | browser and owned children exit after `Browser.close` |
| host-headless-load | optional, on a host: three concurrent headless browsers repeat the loopback page evaluation for the run's duration with no crashed target and no renderer `SIGSYS` exit |

`chromium-desktop-release` adds six:

| Check | Pass condition |
| --- | --- |
| keyboard-input | text typed through the compositor's virtual keyboard arrives as trusted events |
| pointer-input | a click through the compositor's virtual pointer arrives as a trusted event |
| alsa-output | the ALSA default device receives nonzero samples |
| pdf-viewer | the fixture PDF's color appears in the rendered page |
| devtools-frontend | the Elements and Console panels open |
| no-helium-services | the net log of a fresh profile names none of Helium's hosts |

The headless run refuses root and requires unprivileged user namespaces. No
check may use `--no-sandbox`, `--single-process`, or `--no-zygote`.

Root executables carry RUNPATH `$ORIGIN/lib` and every ELF under `lib/`
carries RUNPATH `$ORIGIN`; the launcher does not set `LD_LIBRARY_PATH`. Bundled
libraries that `dlopen` siblings, including NSS `libsoftokn3` and
`libfreeblpriv3`, rely on the calling object's RUNPATH.

An arm64 archive must also pass the purity gate: extract it and run
`check-purity.sh <dir> aarch64 <llvm-tools-dir>`. It must report `0 impure`,
which proves every shipped ELF names only musl's loader or a library the
package ships, carries no GCC `.comment`, and references no glibc, libgcc, or
libstdc++ symbols.

These checks are the whole automated package acceptance. CHB-8 tracks the rows
below.

## Observations still to automate

A result is `passed`, `failed`, or `not-executed`; missing data is not a pass.
Rows a workstation check already covers matter for the appliance only.

| Check | Procedure and exact pass condition | Negative control or regression case |
| --- | --- | --- |
| navigation-tabs | open local A, navigate to B, back to A; create a second tab, switch, and close it; require expected target URLs and active content | target creation alone cannot pass tab switching |
| settings | navigate to settings, wait for actual settings controls, change one harmless preference and read it back | a nonempty HTML shell or blank WebUI cannot pass |
| privacy-defaults | compare the new profile's defaults to the pinned ungoogled-chromium patches; verify blocked Google and service behavior through local observations where possible | inherited Chromium defaults cannot be normalized away |
| native-adblock | with the default preference, a blocked URL never reaches the server or executes, and an allowed sibling URL does both | with `helium.adblock.enabled` false in a separate profile, the blocked URL reaches the server |
| extension | load the test extension in `tests/fixtures/extension` and require its page-visible action | a prepopulated fixture variable without a live extension cannot pass |
| download | download fixture bytes, wait for CDP completion, compare actual file bytes | missing, partial or wrong bytes fail |
| file-chooser | open actual single and multiple file inputs through Wayland input, submit the chosen file to the loopback server and compare exact bytes; cancel a second picker; use Ctrl+S and save the page through the picker | DOM filename text without uploaded bytes, an exited browser, missing cancellation, or missing save output fails |
| profile-restart | set a harmless preference and local persistent storage, close, restart with the same disposable profile, and read both back | a fresh-profile rerun cannot satisfy persistence |
| keyboard | send text with Wayland virtual-keyboard input, assert actual input and change events and final text | CDP assignment or CDP keyboard dispatch cannot satisfy native Wayland input |
| clipboard | copy a unique sentinel with `wl-copy`, paste with native keyboard into the fixture input; copy selected browser text and require `wl-paste` to return it | permission errors, empty text, or a clipboard set through CDP fails |
| fonts | render serif, sans and monospace samples and verify distinct measured widths and families plus visible glyphs; inspect bundled fontconfig aliases | a single fallback face for every family fails |
| software-graphics | CDP GPU information identifies software rendering and the browser renders the fixture without a passed-through GPU device: Mesa llvmpipe on amd64, ANGLE/SwiftShader on arm64 | `--disable-gpu`, the compositor's pixman setting alone, or a non-software renderer cannot pass |
| hardware-graphics | on a workstation with a GPU, GPU information identifies the host's Mesa driver | llvmpipe or SwiftShader fails |
| media | pinned local media reaches the required playback state with decoded frames and audio-track observations | renaming the codec fixture or disabling media checks fails |
| tls-trust | the normal verifier accepts the local chain after importing its CA into a disposable NSS store; rejects the same chain without that CA, a wrong hostname, and an expired leaf | no ignore-certificate switch, SPKI exception, CDP security override, or navigation through an interstitial may authorize success |
| sandbox-other-processes | retain process-type-specific GPU and utility sandbox observations; GPU aux info reports sandboxed where required | do not apply renderer rules to every helper or exempt all utilities |
| abnormal-shutdown | after a timeout or crash, no owned descendants remain after the cleanup deadline | the cases must exercise TERM, KILL and reap behavior |

Use CDP for page content and WebUI only where it reaches the real control. Use
compositor input for keyboard, clipboard and native chrome. If the UI differs
from the source, diagnose the missing feature instead of weakening the
observation.

The fixture's network resolver maps ad-like domains to loopback. Keep fixed
local content and record server hits. Do not download filter lists for a
blocking test; use the bundled lists. Never use an unrelated test extension as
the blocker.

### Verify TLS without a bypass

The headless Chromium fixture passes an SPKI exception, so it does not prove
certificate trust. Add a test-only CA and a locally served leaf chain with
localhost and 127.0.0.1 SANs, plus wrong-hostname and expired-leaf cases.
Generate short-lived fixtures within the attempt using the pinned NSS
`certutil`, or validate committed fixture dates before use. Never use
wall-clock changes to make a certificate pass. Keep test keys confined to
public test fixtures or scratch.

Chromium's Linux certificate-management guide (`cert_management.md`) says the
normal NSS store is under `.local/share/pki/nssdb`, with legacy `.pki/nssdb`
used if already present. Use a fresh isolated HOME so there is no legacy
ambiguity. The harness must create and import only inside that HOME:

```sh
mkdir -p "$HOME/.local/share/pki/nssdb"
certutil -N --empty-password -d "sql:$HOME/.local/share/pki/nssdb"
certutil -A -d "sql:$HOME/.local/share/pki/nssdb" \
    -n chromium-local-test-ca -t 'C,,' -i "$TEST_CA_PEM"
```

`TEST_CA_PEM` names that attempt's test CA. Restart the browser after
trust-store changes. Require the trusted page's expected JavaScript, content and
`Security` state. Require the untrusted, wrong-host and expired cases to yield
an actual certificate failure and no fixture content. Inspect every launched
process argv and reject all certificate-verification overrides.

### Prove Chromium's sandbox rather than the container's

Run the browser as a nonroot user. Reject `CHROMIUM_TEST_NO_SANDBOX=1` instead
of ignoring it, and reject sandbox-disable flags in the launcher, browser,
renderer, GPU and utility argv. Do not count a failed sandbox check as a pass
because the host is inconvenient.

For an alive renderer record PID, parent identity, argv, `NoNewPrivs`,
`Seccomp`, `Seccomp_filters` when available, and
`/proc/<pid>/ns/{user,pid,net}` identities. Record browser and container
baselines for comparison. Require `NoNewPrivs=1` and `Seccomp=2`, Chromium's
own sandbox status, and evidence of Chromium-created namespace or filter
isolation relative to those baselines.

A renderer may share a namespace with its zygote. An inherited container filter
by itself does not prove a Chromium filter. If `/proc` or status cannot supply
the distinction, leave that check unverified and require a normal-user run on
the target host. The privileged Docker path may be used for diagnosis, with the
privilege level recorded; it never replaces a normal-user run. Do not add
privilege to the delivered launcher.
