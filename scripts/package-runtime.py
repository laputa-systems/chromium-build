#!/usr/bin/env python3
"""Package a staged runtime as a self-contained, relocatable bundle."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

import linux_product
import linux_runtime
import static_package_helpers
from script_support import JsonObject

HOST_LIBRARIES = linux_runtime.MUSL_LIBRARIES
GLIBC = linux_runtime.GLIBC_LIBRARIES
LIBRARY_DIRECTORIES = (Path("/usr/lib"), Path("/lib"))
NSS_MODULES = ("libsoftokn3.so", "libfreeblpriv3.so", "libfreebl3.so", "libnssckbi.so")
FONT_ROOT = Path("/usr/share/fonts/noto")
FONTCONFIG_CONFD = Path("/etc/fonts/conf.d")

FONTS_CONF = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir prefix="relative">../fonts</dir>
  <cachedir prefix="xdg">fontconfig</cachedir>
  <include ignore_missing="yes">conf.d</include>
</fontconfig>
"""

LAUNCHER = """#!/bin/sh
set -eu
self=$(readlink -f -- "$0")
root=${self%/*}
LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
FONTCONFIG_FILE="$root/fontconfig/fonts.conf"
FONTCONFIG_PATH="$root/fontconfig"
export LD_LIBRARY_PATH FONTCONFIG_FILE FONTCONFIG_PATH
exec "$root/chrome" "$@"
"""

HELIUM_LAUNCHER = """#!/bin/sh
set -eu
self=$(readlink -f -- "$0")
root=${self%/*}
LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
FONTCONFIG_FILE="$root/fontconfig/fonts.conf"
FONTCONFIG_PATH="$root/fontconfig"
export LD_LIBRARY_PATH FONTCONFIG_FILE FONTCONFIG_PATH
exec "$root/helium" "$@"
"""

HEADLESS_LAUNCHER = """#!/bin/sh
set -eu
self=$(readlink -f -- "$0")
root=${self%/*}
FONTCONFIG_FILE="$root/fontconfig/fonts.conf"
FONTCONFIG_PATH="$root/fontconfig"
export FONTCONFIG_FILE FONTCONFIG_PATH
exec "$root/headless_shell" "$@"
"""


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def needed(path: Path) -> list[str]:
    output = subprocess.run(["llvm-readelf", "-d", str(path)], check=True, capture_output=True, text=True).stdout
    return re.findall(r"\(NEEDED\).*?Shared library: \[([^\]]+)\]", output)


def is_elf(path: Path) -> bool:
    with path.open("rb") as stream:
        return stream.read(4) == b"\x7fELF"


def find_library(name: str) -> Path:
    for directory in LIBRARY_DIRECTORIES:
        candidate = directory / name
        if candidate.exists():
            return candidate
    raise RuntimeError(f"shared library {name} is not in the build image")


def bundle_libraries(root: Path) -> list[str]:
    lib = root / "lib"
    lib.mkdir()
    pending = [root / "chrome"]
    for name in NSS_MODULES:
        shutil.copy2(find_library(name), lib / name, follow_symlinks=True)
        pending.append(lib / name)
    copied = set(NSS_MODULES)
    while pending:
        for name in needed(pending.pop()):
            if name in GLIBC:
                raise RuntimeError(f"bundle would require glibc: {name}")
            if name in HOST_LIBRARIES or name in copied:
                continue
            shutil.copy2(find_library(name), lib / name, follow_symlinks=True)
            copied.add(name)
            pending.append(lib / name)
    return sorted(copied)


def audit_closure(root: Path) -> None:
    present = {path.name for path in (root / "lib").iterdir()}
    for path in [root / "chrome", *sorted((root / "lib").iterdir())]:
        missing = [name for name in needed(path) if name not in present and name not in HOST_LIBRARIES]
        if missing:
            raise RuntimeError(f"{path.name} needs libraries outside the bundle: {missing}")


def bundle_fonts(root: Path) -> None:
    if not any(FONT_ROOT.rglob("*.[ot]tf")):
        raise RuntimeError(f"no fonts under {FONT_ROOT}")
    shutil.copytree(FONT_ROOT, root / "fonts" / FONT_ROOT.name, symlinks=False)
    confd = root / "fontconfig" / "conf.d"
    confd.mkdir(parents=True)
    for path in sorted(FONTCONFIG_CONFD.glob("*.conf")):
        shutil.copy2(path, confd / path.name, follow_symlinks=True)
    (root / "fontconfig" / "fonts.conf").write_text(FONTS_CONF, encoding="utf-8")


def stage_manifest(stage: Path, product: str) -> JsonObject:
    manifest = json.loads((stage / "runtime-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") != "complete":
        raise RuntimeError("staged runtime is incomplete; run stage-runtime first")
    if product == "helium" and manifest.get("product") != "helium":
        raise RuntimeError("staged runtime is not a Helium runtime")
    if product == "chromium-desktop" and manifest.get("product") != "chromium":
        raise RuntimeError("staged runtime is not a Chromium desktop runtime")
    return manifest


def copy_staged(stage: Path, destination: Path, manifest: JsonObject) -> None:
    for entry in manifest["files"]:
        relative = PurePosixPath(entry["path"])
        source = stage / relative
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if digest(target) != entry["sha256"]:
            raise RuntimeError(f"staged file changed after staging: {relative}")


def package_chromium(stage: Path, output: Path) -> None:
    manifest = stage_manifest(stage, "chromium")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=output.parent))
    try:
        temporary.chmod(0o755)
        copy_staged(stage, temporary, manifest)
        libraries = bundle_libraries(temporary)
        audit_closure(temporary)
        bundle_fonts(temporary)
        launcher = temporary / "chromium"
        launcher.write_text(LAUNCHER, encoding="utf-8")
        for path in temporary.rglob("*"):
            if path.is_dir() or path.name in {"chrome", "chromium"} or (path.parent.name == "lib" and is_elf(path)):
                path.chmod(0o755)
            else:
                path.chmod(0o644)
        files = sorted(path for path in temporary.rglob("*") if path.is_file())
        packaged = {
            "schema": 1,
            "status": "complete",
            "launcher": "chromium",
            "chrome": "chrome",
            "stage": str(stage),
            "host_requirements": sorted(HOST_LIBRARIES & {name for name in needed(temporary / "chrome")}),
            "bundled_libraries": libraries,
            "files": [
                {"path": str(path.relative_to(temporary)), "size": path.stat().st_size, "sha256": digest(path)}
                for path in files
            ],
        }
        (temporary / "package-manifest.json").write_text(json.dumps(packaged, indent=2) + "\n", encoding="utf-8")
        if output.exists():
            shutil.rmtree(output)
        os.replace(temporary, output)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    print(f"package: {len(libraries)} libraries and {len(files)} files bundled at {output}")


def product_identity() -> tuple[str, int, str]:
    import linux_product

    product = linux_product.resolve(
        "helium",
        os.environ.get("CHROMIUM_ARCH", "amd64"),
        os.environ.get("CHROMIUM_PROFILE", "helium-wayland-release"),
    )
    if not product.product_version:
        raise RuntimeError("Helium product version is missing from the inputs lock")
    revision = json.loads(product.inputs_lock.read_text(encoding="utf-8"))["product"]["package_revision"]
    return product.product_version, revision, product.arch


def archive_name(version: str, revision: int, architecture: str = "amd64", product: str = "helium") -> str:
    linux_arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(architecture, architecture)
    return f"{product}-{version}-r{revision}-linux-{linux_arch}-musl"


def archive_package(
    package: Path,
    archive_root: str,
    artifacts: Path,
    verify,
) -> tuple[Path, Path]:
    artifacts.mkdir(parents=True, exist_ok=True)
    archive = artifacts / f"{archive_root}.tar.xz"
    checksum = artifacts / f"{archive.name}.sha256"
    temporary = artifacts / f".{archive.name}.tmp-{os.getpid()}"
    try:
        with tarfile.open(temporary, "w:xz", preset=6) as bundle:
            bundle.add(package, arcname=archive_root, recursive=True)
        temporary.chmod(0o644)
        verify(temporary)
        os.replace(temporary, archive)
        checksum_temporary = checksum.with_name(f".{checksum.name}.tmp-{os.getpid()}")
        checksum_temporary.write_text(f"{digest(archive)}  {archive.name}\n", encoding="utf-8")
        os.replace(checksum_temporary, checksum)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return archive, checksum


def verify_archive(archive: Path, archive_root: str, expected: JsonObject) -> None:
    with tempfile.TemporaryDirectory(prefix="helium package verification ") as directory:
        root = Path(directory)
        with tarfile.open(archive, "r:xz") as bundle:
            for member in bundle.getmembers():
                relative = PurePosixPath(member.name)
                if member.name == archive_root and member.isdir():
                    continue
                if relative.is_absolute() or ".." in relative.parts or not member.name.startswith(f"{archive_root}/"):
                    raise RuntimeError(f"archive entry escapes its root: {member.name}")
                if member.isdev():
                    raise RuntimeError(f"archive contains a device: {member.name}")
            bundle.extractall(root, filter="data")
        extracted = root / archive_root
        for entry in expected["files"]:
            path = extracted / entry["path"]
            if not path.is_file() or digest(path) != entry["sha256"]:
                raise RuntimeError(f"archive verification failed for {entry['path']}")
        linux_runtime.audit_tree(
            extracted,
            expected["architecture"],
            gnu_runtime_allowed=linux_runtime.graphics_gnu_allowlist(extracted),
        )


STATIC_HEADLESS_TRACE_REQUIRED_EXACT = (
    "/opt/static-musl/usr/lib/rcrt1.o",
    "obj/headless/headless_shell/headless_shell.o",
    "obj/headless/headless_shell/headless_shell_main.o",
)
STATIC_HEADLESS_TRACE_REQUIRED_SUBSTRINGS = (
    "/opt/static-musl/usr/lib/libc.a",
    "crtbegin",
)
STATIC_HEADLESS_TRACE_FORBIDDEN = (
    ".rustup/",
    "/self-contained/",
    "-linux-gnu/",
    "libc.so",
)


def verify_static_headless_trace(trace: Path, expected_executable_sha256: str) -> None:
    try:
        recorded_sha256, lines = static_package_helpers.parse_static_headless_trace_output(trace, "headless_shell")
    except ValueError as error:
        raise RuntimeError(str(error)) from error
    if recorded_sha256 != expected_executable_sha256:
        raise RuntimeError("static headless linker trace output digest does not match the executable")
    for line in lines:
        for marker in STATIC_HEADLESS_TRACE_FORBIDDEN:
            if marker in line:
                raise RuntimeError(f"static headless linker trace contains forbidden path: {marker}")
        if re.search(r"\.so(\.|$)", line):
            raise RuntimeError(f"static headless linker trace references a shared library: {line}")
    line_set = set(lines)
    for required in STATIC_HEADLESS_TRACE_REQUIRED_EXACT:
        if required not in line_set:
            raise RuntimeError(f"static headless linker trace does not bind headless_shell ({required} missing)")
    for marker in STATIC_HEADLESS_TRACE_REQUIRED_SUBSTRINGS:
        if not any(marker in line for line in lines):
            raise RuntimeError(f"static headless linker trace does not name {marker}")


def verify_static_headless_provenance(
    link: object,
    binary: Path,
    trace: Path,
    root: Path | None = None,
    *,
    seed_patches: Path | None = None,
    expected_builder_image: str | None = None,
    expected_producer_revision: str | None = None,
) -> JsonObject:
    if not isinstance(link, dict):
        raise TypeError("static headless provenance must be a JSON object")
    if type(link.get("schema")) is not int or link["schema"] != 1:
        raise RuntimeError("static headless provenance requires schema 1")
    slice_name = link.get("slice")
    if slice_name not in ("s2", "s3"):
        raise RuntimeError("static headless provenance requires slice s2 or s3")
    producer_revision = link.get("producer_revision")
    if not isinstance(producer_revision, str) or not re.fullmatch(r"[0-9a-f]{40}", producer_revision):
        raise RuntimeError("static headless provenance requires a 40-hex producer_revision")
    required_revision = (
        expected_producer_revision
        if expected_producer_revision is not None
        else os.environ.get("CHROMIUM_SOURCE_REVISION", "")
    )
    if not isinstance(required_revision, str) or not re.fullmatch(r"[0-9a-f]{40}", required_revision):
        raise RuntimeError("static headless packaging requires CHROMIUM_SOURCE_REVISION or --producer-revision")
    if producer_revision != required_revision:
        raise RuntimeError("static headless provenance producer_revision does not match the expected revision")
    builder_image = link.get("builder_image")
    if not isinstance(builder_image, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", builder_image):
        raise RuntimeError("static headless provenance requires a sha256 builder_image digest")
    current_builder = (
        expected_builder_image
        if expected_builder_image is not None
        else os.environ.get("BUILDER_IMAGE_DIGEST", "")
    )
    if not isinstance(current_builder, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", current_builder):
        raise RuntimeError("static headless packaging requires BUILDER_IMAGE_DIGEST")
    if builder_image != current_builder:
        raise RuntimeError("static headless provenance builder_image does not match BUILDER_IMAGE_DIGEST")
    if link.get("musl_image") != static_package_helpers.MUSL_IMAGE:
        raise RuntimeError("static headless provenance musl_image does not match the pinned musl image")
    repo_root = root or Path(__file__).resolve().parents[1]
    product = linux_product.resolve("chromium", "amd64", "chromium-wayland-release", repo_root)
    lock = json.loads(product.inputs_lock.read_text(encoding="utf-8"))
    expected_clang = lock["toolchain"]["architectures"]["amd64"]["archive_sha256"]
    if link.get("clang_sha256") != expected_clang:
        raise RuntimeError("static headless provenance clang_sha256 does not match config/inputs.lock")
    source_receipt_sha256 = link.get("source_receipt_sha256")
    if not isinstance(source_receipt_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", source_receipt_sha256):
        raise RuntimeError("static headless provenance requires a 64-hex source_receipt_sha256")
    seed_report = seed_patches or Path(os.environ.get("CHROMIUM_METADATA_ROOT", "/work/metadata")) / "patches.json"
    try:
        _, expected_source_receipt = static_package_helpers.static_headless_source_receipt(
            repo_root, seed_report, check_seed_patches=False
        )
    except (OSError, TypeError, ValueError) as error:
        raise RuntimeError(f"cannot verify static headless source_receipt_sha256: {error}") from error
    if source_receipt_sha256 != expected_source_receipt:
        raise RuntimeError("static headless provenance source_receipt_sha256 does not match the recorded source inputs")
    expected_profile = hashlib.sha256(
        static_package_helpers.static_headless_profile(repo_root, lock, slice_name).encode()
    ).hexdigest()
    if link.get("profile_sha256") != expected_profile:
        raise RuntimeError("static headless provenance profile_sha256 does not match the slice profile")
    if not binary.is_file():
        raise RuntimeError("static headless archive requires the recorded static headless executable")
    actual_executable_sha256 = digest(binary)
    if link.get("executable_sha256") != actual_executable_sha256:
        raise RuntimeError("static headless archive requires the recorded static headless executable")
    if not trace.is_file() or link.get("trace_sha256") != digest(trace):
        raise RuntimeError("static headless linker trace does not match the recorded build")
    verify_static_headless_trace(trace, actual_executable_sha256)
    return link


def package_static_headless(
    stage: Path,
    output: Path,
    artifacts: Path,
    provenance: Path,
    revision: int,
    *,
    seed_patches: Path | None = None,
    expected_builder_image: str | None = None,
    expected_producer_revision: str | None = None,
) -> None:
    binary = stage / "headless_shell"
    trace = provenance.with_name("headless_shell.link")
    raw_link = json.loads(provenance.read_text(encoding="utf-8"))
    link = verify_static_headless_provenance(
        raw_link,
        binary,
        trace,
        seed_patches=seed_patches,
        expected_builder_image=expected_builder_image,
        expected_producer_revision=expected_producer_revision,
    )
    headers = linux_runtime.readelf_output(binary)
    browser = linux_runtime.parse_readelf(binary, PurePosixPath(binary.name), headers)
    if browser.elf_class != "ELF64" or browser.machine not in linux_runtime.MACHINES["amd64"]:
        raise RuntimeError("static headless executable must be an x86-64 ELF64 binary")
    if browser.interpreter is not None or browser.needed or browser.soname:
        raise RuntimeError("static headless executable has dynamic runtime dependencies")
    elf_type = browser.elf_type.split()[0]
    if elf_type != "EXEC" and (elf_type != "DYN" or not re.search(r"\(FLAGS_1\)[^\n]*\bPIE\b", headers)):
        raise RuntimeError("static headless package requires a native executable or PIE")

    version = linux_product.resolve("chromium", "amd64", "chromium-wayland-release").chromium_version
    archive_root = archive_name(version, revision, "amd64", "chromium-headless-shell")
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise RuntimeError(f"static headless package output already exists: {output}")
    with tempfile.TemporaryDirectory(prefix="headless-package-", dir=output.parent) as directory:
        package = Path(directory) / "package"
        package.mkdir()
        executable = package / binary.name
        shutil.copyfile(binary, executable)
        executable.chmod(0o755)
        if digest(executable) != link["executable_sha256"]:
            raise RuntimeError("static headless executable changed while packaging")
        launcher = package / "chromium-headless"
        launcher.write_text(HEADLESS_LAUNCHER, encoding="utf-8")
        launcher.chmod(0o755)
        bundle_fonts(package)
        manifest = {
            "schema": 1,
            "status": "complete",
            "product": "chromium-headless-shell",
            "product_version": version,
            "package_revision": revision,
            "architecture": "amd64",
            "launcher": launcher.name,
            "executable": executable.name,
            "host_requirements": [],
            "bundled_libraries": [],
            "build": link,
            "files": [
                {
                    "path": path.relative_to(package).as_posix(),
                    "size": path.stat().st_size,
                    "sha256": digest(path),
                    "mode": oct(path.stat().st_mode & 0o7777),
                }
                for path in sorted(package.rglob("*")) if path.is_file()
            ],
        }
        (package / "package-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        archive, checksum = archive_package(
            package, archive_root, artifacts, lambda path: verify_archive(path, archive_root, manifest),
        )
        package.rename(output)
    print(f"package: {archive} ({checksum})")


def package_helium(stage: Path, output: Path, artifacts: Path, desktop: linux_product.Desktop | None = None) -> None:
    desktop = desktop or linux_product.desktop("helium", "helium-wayland-release")
    assert desktop is not None
    if desktop.name == "helium":
        version, revision, architecture = product_identity()
    else:
        product = linux_product.resolve(desktop.name, os.environ.get("CHROMIUM_ARCH", "amd64"), "chromium-wayland-release")
        revision = json.loads(product.inputs_lock.read_text(encoding="utf-8"))["chromium"]["package_revision"]
        version, architecture = product.chromium_version, product.arch
    manifest = stage_manifest(stage, "helium" if desktop.name == "helium" else "chromium-desktop")
    launcher_name = "helium-wrapper" if desktop.name == "helium" else "chromium"
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=output.parent))
    try:
        temporary.chmod(0o755)
        copy_staged(stage, temporary, manifest)
        bundle_fonts(temporary)
        launcher = temporary / launcher_name
        launcher.write_text(HELIUM_LAUNCHER if desktop.name == "helium" else LAUNCHER, encoding="utf-8")
        for path in temporary.rglob("*"):
            if path.is_dir():
                path.chmod(0o755)
            elif path.name == "chrome_sandbox":
                path.chmod(0o4755)
            elif path.name == launcher_name or path.name == desktop.executable or is_elf(path):
                path.chmod(0o755)
            else:
                path.chmod(0o644)
        audit = linux_runtime.audit_tree(
            temporary,
            architecture,
            gnu_runtime_allowed=linux_runtime.graphics_gnu_allowlist(temporary),
        )
        browser = linux_runtime.inspect_elf(temporary / desktop.executable, temporary)
        files = sorted(path for path in temporary.rglob("*") if path.is_file())
        packaged = {
            "schema": 1,
            "status": "complete",
            "product": desktop.name,
            "product_version": version,
            "architecture": architecture,
            "launcher": launcher_name,
            "executable": desktop.executable,
            "stage": str(stage),
            "host_requirements": sorted(HOST_LIBRARIES & set(browser.needed)),
            "bundled_libraries": sorted(
                path.name for path in (temporary / "lib").iterdir() if is_elf(path)
            ) if (temporary / "lib").is_dir() else [],
            "audit": audit,
            "files": [
                {
                    "path": path.relative_to(temporary).as_posix(),
                    "size": path.stat().st_size,
                    "sha256": digest(path),
                    "mode": oct(path.stat().st_mode & 0o7777),
                }
                for path in files
            ],
        }
        (temporary / "package-manifest.json").write_text(json.dumps(packaged, indent=2) + "\n", encoding="utf-8")
        archive_root = archive_name(version, revision, architecture, desktop.name)
        archive, checksum = archive_package(
            temporary,
            archive_root,
            artifacts,
            lambda path: verify_archive(path, archive_root, packaged),
        )
        if output.exists():
            shutil.rmtree(output)
        os.replace(temporary, output)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    print(f"package: {len(packaged['bundled_libraries'])} libraries and {len(files)} files at {output}")
    print(f"package: {archive} ({checksum})")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--product", choices=("chromium", "helium"), default=os.environ.get("CHROMIUM_PRODUCT", "chromium"))
    parser.add_argument("--artifacts", type=Path, default=Path(os.environ.get("CHROMIUM_ARTIFACTS_ROOT", "/work/artifacts")))
    parser.add_argument("--static-headless-revision", type=int, help="package the recorded static headless build as this revision")
    parser.add_argument("--build-provenance", type=Path, help="static headless provenance.json beside its recorded linker trace")
    parser.add_argument("--seed-patches", type=Path, help="prepared source patches.json report for static headless verification")
    parser.add_argument("--builder-image-digest", help="expected sha256 builder image digest (defaults to BUILDER_IMAGE_DIGEST)")
    parser.add_argument("--producer-revision", help="expected 40-hex producer Git revision (defaults to CHROMIUM_SOURCE_REVISION)")
    args = parser.parse_args()
    if args.static_headless_revision is not None:
        if args.static_headless_revision <= 0 or args.build_provenance is None or args.product != "chromium":
            parser.error("static headless packaging requires Chromium, a positive revision and build provenance")
        package_static_headless(
            args.stage,
            args.output,
            args.artifacts,
            args.build_provenance,
            args.static_headless_revision,
            seed_patches=args.seed_patches,
            expected_builder_image=args.builder_image_digest,
            expected_producer_revision=args.producer_revision,
        )
        return
    if args.build_provenance is not None:
        parser.error("--build-provenance requires --static-headless-revision")
    profile = os.environ.get("CHROMIUM_PROFILE", linux_product.DEFAULT_PROFILES[args.product])
    desktop = linux_product.desktop(args.product, profile)
    if desktop:
        package_helium(args.stage, args.output, args.artifacts, desktop)
    else:
        package_chromium(args.stage, args.output)


if __name__ == "__main__":
    main()
