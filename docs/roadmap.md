# Roadmap

This is the single plan for this repository: all current and future work, and the handoff for resuming it. Campaigns are sections below, and their items interleave in **Sequence**. "Resume the roadmap" means continue from **Status**.

## Status

- **State:** static-musl Linux migration active under the
  [fleet requirement](https://github.com/laputa-systems/stuff/blob/main/docs/policy-development.md#static-musl-for-owned-linux-builds).
  The owner dropped the Fil-C Hydrogen feasibility campaign on 2026-11-24.
- **Next:** qualify the two shipped native helpers first using the
  [static-musl preflight](https://github.com/laputa-systems/chromium-build/blob/a30b744e3f89bf754e9689aa003f84d085abb076/docs/static-musl-linux.md#helpers-first-preflight).
  Pinned Clang/musl C and C++ fixtures ran without a musl loader and
  passed the fleet verifier with link traces. Their static runtime rejected
  dynamic modules, so graphics and NSS remain separate real browser gates.
  The two inspected Helium r6 archives are dynamic; no helper or browser
  product link, sandboxed product run, or release is claimed.
- **Static browser next:** use the [E0 fixture](static-musl-linux.md#experiments)
  to prove Cloud can create its required namespaces and install seccomp as
  an unprivileged user. The local Threadripper run passed. After helper
  qualification and a toolchain pin that passes E-RT-2, the first browser
  checkpoint is [S2 static `headless_shell`](static-musl-linux.md#slice-order).
- Preserve sandbox, Crashpad, graphics, and trust behavior; use the actual
  extracted-package gate before changing any browser pin. A helper-only
  checkpoint does not qualify a dynamic browser.

## Later

Every open ticket in [TODO.md](../TODO.md), in priority order (`todo list`).
