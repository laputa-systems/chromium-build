# Roadmap

This is the single plan for this repository: all current and future work, and the handoff for resuming it. Campaigns are sections below, and their items interleave in **Sequence**. "Resume the roadmap" means continue from **Status**.

## Status

- **State:** static-musl Linux migration active under the
  [fleet requirement](https://github.com/laputa-systems/stuff/blob/main/docs/policy-development.md#static-musl-for-owned-linux-builds).
  The owner dropped the Fil-C Hydrogen feasibility campaign on 2026-11-24.
- **Checkpoint:** the Hydrogen amd64 r3 candidate passed
  [static setuid helper qualification](static-musl-linux.md#hydrogen-amd64-setuid-helper-checkpoint)
  against r2, including runtime RELRO and both sandbox modes. On
  `feat/static-headless-shell`, the non-official amd64 S2 static musl
  `headless_shell` resolved both static `RTLD_NEXT` interposers (`close` in
  `//base` and `localtime`/`localtime_r`/`getaddrinfo` in
  `sandbox/linux/services/libc_interceptor.cc`) with LLD `--wrap`, passed
  `verify-static-elf --trace`, `FROM scratch` no-libc startup/CDP/shutdown,
  Ubuntu 24.04 non-root namespace/seccomp/RELRO/OOPIF/Onefile capture, and the
  three-instance 180-second load check, and was packaged in the
  `chromium-headless-shell` archive layout.
- **Next:** qualify the static `headless_shell` archive in Codex Cloud
  (unprivileged namespace sandbox, R0 setup check, and Extensions R3 Onefile
  capture), advance to S3 (SwiftShader linked through ANGLE) and S6 official
  builds, then headed static `chrome` (S4) and Linux arm64 helper
  qualification. CHB-37 tracks removing the Crashpad handler.

## Later

Every open ticket in [TODO.md](../TODO.md), in priority order (`todo list`).
