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
- **Next:** resolve the [static browser startup constraint](static-musl-linux.md#static-browser-startup-constraint)
  in CHB-40 and qualify the browser's graphics and NSS paths with its
  existing process isolation. The arm64 helper build and qualification
  remain open.

## Later

Every open ticket in [TODO.md](../TODO.md), in priority order (`todo list`).
