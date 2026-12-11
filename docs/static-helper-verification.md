# Verify static Linux helpers in a desktop package

The opt-in check covers `chrome_sandbox` and `chrome_crashpad_handler` for
Chromium or `helium_crashpad_handler` for Helium. It reads the archive checksum,
the package manifest, and the two named helper members. Archive-member sizes
and intended modes must agree with the manifest and the existing desktop
package contract. A mode mismatch rejects the archive as supplied. Verification
works in temporary storage and leaves the archive and acceptance sidecars intact.

## Run the check

Use `docker/musl/verify-static-elf` from [Stuff `d0674912`](https://github.com/laputa-systems/stuff/blob/d0674912e6e79b21de8d6c68c1089d5bbc6e97c3/docker/musl/verify-static-elf).
The check pins that file by SHA-256. Supply the expected full Git revision
of the producer that built the helpers independently of the evidence JSON.

```sh
python3 scripts/qualify-package.py --archive "$candidate_archive" \
  --verify-static-helpers "$builder_evidence/provenance.json" \
  --helper-architecture amd64 --helper-source-revision "$producer_revision" \
  --static-elf-verifier "$pinned_stuff_checkout/docker/musl/verify-static-elf"
```

The trusted builder supplies this evidence outside the archive.

| JSON field | Required value |
| --- | --- |
| `schema` | `1` |
| `source_revision` | Full Git revision of the producer checkout used for the build |
| `product`, `architecture` | Desktop product and matching `amd64` or `arm64` |
| `musl_image` | `ghcr.io/joshuarli/musl-toolchain@sha256:5f6f992eb3c671fde7f41bdd93b07da10ba96bb5a476d99544ad21d6f0dfe9f7` |
| `clang_sha256` | Compiler archive digest for the product and architecture in its producer lock |
| `helpers` | One record for each of the two packaged helper names, with `sha256` for the final linked bytes and `trace_sha256` for its executed LLD trace |

Place each trace beside `provenance.json` as `<helper>.link`. The package
manifest and trusted builder evidence must agree on each helper's digest.
One `verify-static-elf --machine ... --sha256 ... --trace ...` call per helper
then checks the extracted bytes, machine, executable type and static ELF
requirements, and checks its digest-bound trace. The builder remains the trust
source for the command and inputs that produced those bytes. Ordinary browser
qualification continues to use `--report` and its existing behavior checks.

## Preflight evidence

The pinned Clang/musl C and C++ fixtures passed as both members of a synthetic
desktop helper archive. A separate static fixture re-executed and reproduced
the stock musl `dlopen` failure. The public Helium r6 helpers are dynamic.
Real helper links, native sandbox and Crashpad behavior, and browser linkage
remain owner qualification steps. Start with the existing
[helpers-first preflight notes](https://github.com/laputa-systems/chromium-build/blob/a30b744e3f89bf754e9689aa003f84d085abb076/docs/static-musl-linux.md#helpers-first-preflight)
for the target labels, build proof, and native acceptance.
