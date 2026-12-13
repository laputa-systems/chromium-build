"""Verify the setuid sandbox in a Chromium desktop archive against builder link evidence."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

import linux_product
import linux_runtime
from runtime_install import (
    InstallError,
    desktop_for,
    require_regular_file,
    safe_member,
    sidecar_digest,
)
from script_support import JsonObject

MIB = 1024 * 1024
MANIFEST = "package-manifest.json"
# Stuff policy commit 41021d63d56cc9343e86954f060d1d1cf576daa4.
VERIFIER_SHA256 = "fd5290a86575b23431508282379b174850cbe59aed99b5af2584a31e5801e631"
MUSL_IMAGE = "ghcr.io/joshuarli/musl-toolchain@sha256:b546c5462504b0d4c30c5eef39e4b68ae46e9aee829db68e0ee09ea9b746b6d9"
STATIC_HEADLESS_PATCHES = (
    "headless-static-musl.patch",
    "headless-static-mojo-cmsg-warning.patch",
    "headless-static-expat.patch",
    "headless-static-dawn-drm.patch",
    "headless-static-libc-interceptor.patch",
    "headless-static-crashpad-cdefs.patch",
    "headless-static-vulkan.patch",
    "headless-static-crashpad.patch",
)
STATIC_HEADLESS_REQUIRED_SEED_PATCHES = (
    "headless-static-webrtc-ecn-warning.patch",
    "musl-base-linker-wrap-close.patch",
    "musl-mojo-cmsg-sign-compare.patch",
)
STATIC_HEADLESS_TRACE_OUTPUT_PREFIX = "# chromium-build-link-output: "


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def static_headless_source_receipt(
    root: Path,
    seed_patches: Path,
    *,
    check_seed_patches: bool = True,
) -> tuple[JsonObject, str]:
    if not seed_patches.is_file():
        raise ValueError(f"missing seed patches report: {seed_patches}")
    patches = root / "config/patches"
    seed = json.loads(seed_patches.read_text(encoding="utf-8"))
    if not isinstance(seed, dict) or not isinstance(seed.get("local_patches"), list):
        raise TypeError(f"invalid seed patches report: {seed_patches}")
    if check_seed_patches:
        applied = {
            item["name"]: item["sha256"]
            for item in seed["local_patches"]
            if isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("sha256"), str)
        }
        for name in STATIC_HEADLESS_REQUIRED_SEED_PATCHES:
            if applied.get(name) != _file_sha256(patches / name):
                raise ValueError(f"the prepared source needs the current {name}; run update-integration")
    expected: JsonObject = {
        "seed_patches_sha256": _file_sha256(seed_patches),
        "patches": {name: _file_sha256(patches / name) for name in STATIC_HEADLESS_PATCHES},
    }
    canonical = (json.dumps(expected, indent=2, sort_keys=True) + "\n").encode("utf-8")
    return expected, hashlib.sha256(canonical).hexdigest()


def bind_static_headless_trace(raw_trace: str, executable_name: str, executable_sha256: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", executable_sha256):
        raise ValueError("static headless trace binding requires a 64-hex executable sha256")
    return f"{STATIC_HEADLESS_TRACE_OUTPUT_PREFIX}{executable_name} sha256={executable_sha256}\n{raw_trace}"


def parse_static_headless_trace_output(trace: Path, executable_name: str = "headless_shell") -> tuple[str, list[str]]:
    if not trace.is_file():
        raise ValueError(f"missing static headless linker trace: {trace}")
    lines = [line.strip() for line in trace.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    if not lines:
        raise ValueError("static headless linker trace is empty")
    match = re.fullmatch(
        re.escape(f"{STATIC_HEADLESS_TRACE_OUTPUT_PREFIX}{executable_name} sha256=") + r"([0-9a-f]{64})",
        lines[0],
    )
    if match is None:
        raise ValueError("static headless linker trace is missing its recorded link output binding")
    body = lines[1:]
    if not body:
        raise ValueError("static headless linker trace has no linker inputs")
    for line in body:
        if line.startswith("#"):
            raise ValueError(f"static headless linker trace contains unexpected comment line: {line}")
    return match.group(1), body


def static_headless_profile(root: Path, lock: JsonObject, slice_name: str) -> str:
    if slice_name not in ("s2", "s3"):
        raise ValueError(f"unsupported static headless slice: {slice_name}")
    profile = (root / "config/profiles/headless-static.gn").read_text(encoding="utf-8")
    profile = profile.replace("@TARGET_CPU@", "x64").replace("@CLANG_MAJOR@", lock["toolchain"]["version"].split(".")[0])
    if slice_name == "s3":
        for name in ("enable_swiftshader", "angle_enable_vulkan", "angle_enable_swiftshader"):
            profile = profile.replace(f"{name} = false\n", f"{name} = true\n")
        profile += 'angle_shared_libvulkan = false\nangle_vulkan_loader_dir = "//third_party/static_vulkan"\n'
    return profile


def unique_object(pairs: list[tuple[str, object]]) -> JsonObject:
    result: JsonObject = {}
    for name, value in pairs:
        if name in result:
            raise InstallError(f"duplicate JSON field: {name}")
        result[name] = value
    return result


def read_file(path: Path, limit: int) -> bytes:
    require_regular_file(path, path.name)
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise InstallError(f"{path.name}: expected 1 to {limit} bytes")
    return data


def read_object(path: Path, limit: int) -> JsonObject:
    value = json.loads(read_file(path, limit), object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise InstallError(f"{path.name}: expected a JSON object")
    return value


def extract_helpers(archive: Path, root_name: str, limits: dict[str, int], scratch: Path) -> dict[str, tarfile.TarInfo]:
    selected: dict[str, tarfile.TarInfo] = {}
    expanded = 0
    with tarfile.open(archive, "r|xz") as bundle:
        for count, member in enumerate(bundle, 1):
            expanded += member.size
            if member.size < 0 or expanded > 4096 * MIB or count > 16_384:
                raise InstallError("archive exceeds the static helper scan limits")
            relative = safe_member(member, root_name)
            if len(relative.parts) != 2 or relative.name not in limits:
                continue
            name = relative.name
            if name in selected:
                raise InstallError(f"archive contains duplicate {name}")
            if member.name != f"{root_name}/{name}" or not member.isfile() or member.issparse():
                raise InstallError(f"{name}: expected a regular archive member at the exact package path")
            if not 0 < member.size <= limits[name]:
                raise InstallError(f"{name}: archive member exceeds its byte limit or is empty")
            stream = bundle.extractfile(member)
            if stream is None:
                raise InstallError(f"{name}: archive member has no file data")
            with stream:
                data = stream.read(member.size)
            if len(data) != member.size:
                raise InstallError(f"{name}: truncated archive member")
            (scratch / name).write_bytes(data)
            selected[name] = member
    for name in limits:
        if name not in selected:
            raise InstallError(f"archive is missing {name}")
    return selected


def run_verifier(verifier: Path, arguments: list[Path | str]) -> None:
    result = subprocess.run([sys.executable, "-I", str(verifier), *map(str, arguments)],
                            capture_output=True, text=True, timeout=60, check=False)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
        raise InstallError(detail)


def verify(archive: Path, architecture: str, source_revision: str, verifier: Path, provenance: Path) -> None:
    if not re.fullmatch(r"[a-f0-9]{40}", source_revision):
        raise InstallError("expected a full producer Git source revision")
    if architecture != "amd64":
        raise InstallError("static helper verification is amd64-only")
    if not archive.name.endswith("-linux-x86_64-musl.tar.xz"):
        raise InstallError(f"archive filename does not match expected architecture {architecture}")
    desktop = desktop_for(archive.name.partition("-")[0])
    if desktop.name != "chromium":
        raise InstallError("static helper verification requires a Chromium desktop archive")
    require_regular_file(archive, "archive")
    if archive.stat().st_size > 1024 * MIB:
        raise InstallError("archive exceeds the static helper compressed byte limit")
    checksum = archive.with_name(archive.name + ".sha256")
    require_regular_file(checksum, "archive checksum")
    if checksum.stat().st_size > 4096:
        raise InstallError("archive checksum exceeds the static helper byte limit")
    sidecar_digest(archive)

    verifier_data = read_file(verifier, MIB)
    if hashlib.sha256(verifier_data).hexdigest() != VERIFIER_SHA256:
        raise InstallError("static ELF verifier does not match the pinned Stuff policy")
    modes = {"chrome_sandbox": 0o4755}
    with tempfile.TemporaryDirectory(prefix="static-helpers-", dir=os.environ.get("TMPDIR") or None) as directory:
        scratch = Path(directory)
        members = extract_helpers(archive, archive.name.removesuffix(".tar.xz"),
                                  {MANIFEST: 4 * MIB, **dict.fromkeys(modes, 64 * MIB)}, scratch)
        manifest = read_object(scratch / MANIFEST, 4 * MIB)
        identity = {"schema": 1, "status": "complete", "product": desktop.name, "architecture": architecture,
                    "executable": desktop.executable, "launcher": desktop.launcher}
        for key, expected in identity.items():
            observed = manifest.get(key)
            if type(observed) is not type(expected) or observed != expected:
                raise InstallError(f"package manifest has the wrong {key}, expected {expected}")
        version = manifest.get("product_version")
        if not isinstance(version, str) or not version or not archive.name.startswith(f"{desktop.name}-{version}-"):
            raise InstallError("package manifest version does not match the archive filename")
        if not isinstance(manifest.get("files"), list):
            raise InstallError("package manifest has no files list")
        pinned_verifier = scratch / "verify-static-elf"
        pinned_verifier.write_bytes(verifier_data)
        helper_digests: dict[str, str] = {}
        for name, mode in modes.items():
            path = scratch / name
            entries = [entry for entry in manifest["files"] if isinstance(entry, dict)
                       and isinstance(entry.get("path"), str) and PurePosixPath(entry["path"]) == PurePosixPath(name)]
            if len(entries) != 1 or entries[0]["path"] != name:
                raise InstallError(f"package manifest must list {name} exactly once")
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            entry = entries[0]
            if entry.get("sha256") != digest or entry.get("size") != members[name].size:
                raise InstallError(f"{name}: archive bytes do not match the package manifest")
            if entry.get("mode") != oct(mode) or members[name].mode != mode:
                raise InstallError(f"{name}: package mode differs from the desktop manifest contract")
            output = linux_runtime.readelf_output(path)
            elf = linux_runtime.parse_readelf(path, PurePosixPath(name), output)
            if elf.machine not in linux_runtime.MACHINES[architecture]:
                raise InstallError(f"{name}: expected {architecture} ELF machine, found {elf.machine}")
            kind = elf.elf_type.split()[0]
            if kind != "EXEC" and (kind != "DYN" or not re.search(r"\(FLAGS_1\)[^\n]*\bPIE\b", output)):
                raise InstallError(f"{name}: expected a native executable or PIE")
            helper_digests[name] = digest

        evidence = read_object(provenance, MIB)
        lock = Path(__file__).resolve().parents[1] / linux_product.CONFIG_FILES[desktop.name]["inputs"]
        clang = read_object(lock, MIB)["toolchain"]["architectures"][architecture]["archive_sha256"]
        evidence_identity = {"schema": 1, "source_revision": source_revision, "musl_image": MUSL_IMAGE,
                             "architecture": architecture, "product": desktop.name, "clang_sha256": clang}
        for key, expected in evidence_identity.items():
            observed = evidence.get(key)
            if type(observed) is not type(expected) or observed != expected:
                raise InstallError(f"link provenance has the wrong {key}, expected {expected}")
        helpers = evidence.get("helpers")
        if not isinstance(helpers, dict) or helpers.keys() != modes.keys():
            raise InstallError("link provenance must cover only chrome_sandbox")
        for name, digest in helper_digests.items():
            proof = helpers[name]
            if not isinstance(proof, dict) or proof.get("sha256") != digest:
                raise InstallError(f"{name}: packaged bytes do not match the linked helper digest")
            trace = provenance.parent / f"{name}.link"
            trace_data = read_file(trace, 16 * MIB)
            if hashlib.sha256(trace_data).hexdigest() != proof.get("trace_sha256"):
                raise InstallError(f"{name}: linker trace digest does not match the provenance")
            scratch_trace = scratch / trace.name
            scratch_trace.write_bytes(trace_data)
            run_verifier(pinned_verifier, ["--machine", "x86_64", "--sha256", digest, "--trace", scratch_trace, scratch / name])
