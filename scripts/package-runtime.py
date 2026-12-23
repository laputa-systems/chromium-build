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
import release_notices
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
FONTCONFIG_FILE="$root/fontconfig/fonts.conf"
FONTCONFIG_PATH="$root/fontconfig"
GBM_BACKENDS_PATH="$root/lib/gbm"
export FONTCONFIG_FILE FONTCONFIG_PATH GBM_BACKENDS_PATH
exec "$root/chrome" "$@"
"""

SYSTEM_MESA_LAUNCHER = """#!/bin/sh
set -eu
self=$(readlink -f -- "$0")
root=${self%/*}
FONTCONFIG_FILE="$root/fontconfig/fonts.conf"
FONTCONFIG_PATH="$root/fontconfig"
export FONTCONFIG_FILE FONTCONFIG_PATH
exec "$root/chrome" "$@"
"""

HELIUM_LAUNCHER = """#!/bin/sh
set -eu
self=$(readlink -f -- "$0")
root=${self%/*}
FONTCONFIG_FILE="$root/fontconfig/fonts.conf"
FONTCONFIG_PATH="$root/fontconfig"
GBM_BACKENDS_PATH="$root/lib/gbm"
export FONTCONFIG_FILE FONTCONFIG_PATH GBM_BACKENDS_PATH
exec "$root/helium" "$@"
"""

ARCHIVE_NAME = re.compile(
    r"^(?P<product>helium|chromium)-(?P<version>[0-9]+(?:\.[0-9]+)*)-"
    r"r(?P<revision>[0-9]+)-linux-(?P<linux_arch>x86_64|aarch64)-musl\.tar\.xz$"
)
ARCHITECTURES = {"x86_64": "amd64", "aarch64": "arm64"}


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
        linux_runtime.apply_runpaths(temporary)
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


def add_package_tree(bundle: tarfile.TarFile, package: Path, archive_root: str) -> None:
    def add(path: Path, arcname: str) -> None:
        info = bundle.gettarinfo(str(path), arcname=arcname)
        if info is None:
            return
        info.uid = 0
        info.gid = 0
        info.uname = "root"
        info.gname = "root"
        info.mtime = 0
        if info.isreg():
            info.mode = path.stat().st_mode & 0o7777
            with path.open("rb") as stream:
                bundle.addfile(info, stream)
        else:
            if info.isdir():
                info.mode = 0o755
            bundle.addfile(info)

    add(package, archive_root)
    for path in sorted(package.rglob("*"), key=lambda entry: entry.relative_to(package).as_posix()):
        relative = path.relative_to(package).as_posix()
        add(path, f"{archive_root}/{relative}")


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
            add_package_tree(bundle, package, archive_root)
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
            system_libraries=linux_runtime.system_libraries(expected),
        )


def verify_source_sidecar(archive: Path) -> None:
    sidecar = archive.with_name(archive.name + ".sha256")
    if not sidecar.is_file():
        return
    fields = sidecar.read_text(encoding="utf-8").split()
    if not fields or len(fields[0]) != 64 or any(character not in "0123456789abcdefABCDEF" for character in fields[0]):
        raise RuntimeError(f"archive checksum is malformed: {sidecar}")
    if fields[0].lower() != digest(archive):
        raise RuntimeError(f"archive checksum does not match: {archive}")


def extract_archive(archive: Path, directory: Path) -> tuple[Path, str, dict[str, int]]:
    archive_root = archive.name.removesuffix(".tar.xz")
    modes: dict[str, int] = {}
    with tarfile.open(archive, "r:xz") as bundle:
        names = set()
        for member in bundle.getmembers():
            relative = PurePosixPath(member.name)
            if member.name == archive_root and member.isdir():
                continue
            if relative.is_absolute() or ".." in relative.parts or not member.name.startswith(f"{archive_root}/"):
                raise RuntimeError(f"archive entry escapes its root: {member.name}")
            if member.isdev() or member.isfifo():
                raise RuntimeError(f"archive contains a device: {member.name}")
            name = member.name[len(archive_root) + 1 :]
            if name in names:
                raise RuntimeError(f"archive contains a duplicate entry: {member.name}")
            names.add(name)
            modes[name] = member.mode & 0o7777
        bundle.extractall(directory, filter="data")
    root = directory / archive_root
    if not root.is_dir():
        raise RuntimeError(f"archive has no root directory: {archive_root}")
    for name, mode in modes.items():
        path = root / name
        if path.is_symlink():
            continue
        if path.is_dir():
            path.chmod(0o755)
        elif path.is_file():
            path.chmod(mode)
    return root, archive_root, modes


def verify_source_manifest(root: Path) -> JsonObject:
    manifest_path = root / "package-manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError("archive package has no package-manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != 1 or manifest.get("status") != "complete":
        raise RuntimeError("archive package manifest is incomplete or has an unsupported schema")
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise RuntimeError("archive package manifest has no files")
    names = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise TypeError("archive package manifest has an invalid file entry")
        relative = PurePosixPath(entry["path"])
        if relative.is_absolute() or ".." in relative.parts or str(relative) in names:
            raise RuntimeError(f"archive package manifest has an unsafe or duplicate path: {entry['path']}")
        names.add(str(relative))
        path = root / relative
        if not path.is_file() or path.is_symlink():
            raise RuntimeError(f"archive package file is missing: {relative}")
        if digest(path) != entry.get("sha256"):
            raise RuntimeError(f"archive package file digest does not match: {relative}")
    actual = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    }
    unexpected = sorted(actual - names - {"package-manifest.json"})
    if unexpected:
        raise RuntimeError(f"archive contains files outside its manifest: {unexpected[:5]}")
    return manifest


def repack_archive(
    source: Path,
    output: Path,
    artifacts: Path,
    revision: int | None = None,
    gbm_backend: Path | None = None,
) -> Path:
    match = ARCHIVE_NAME.fullmatch(source.name)
    if match is None:
        raise RuntimeError(f"unsupported archive name: {source.name}")
    product = match["product"]
    source_revision = int(match["revision"])
    target_revision = source_revision + 1 if revision is None else revision
    if target_revision <= source_revision:
        raise RuntimeError(f"target revision {target_revision} must exceed source revision {source_revision}")
    verify_source_sidecar(source)
    output.parent.mkdir(parents=True, exist_ok=True)
    extraction = Path(tempfile.mkdtemp(prefix=f".{output.name}.source-", dir=output.parent))
    temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=output.parent))
    try:
        extraction.chmod(0o755)
        temporary.chmod(0o755)
        root, _, modes = extract_archive(source, extraction)
        manifest = verify_source_manifest(root)
        architecture = ARCHITECTURES[match["linux_arch"]]
        if manifest.get("product") != product:
            raise RuntimeError("archive package manifest product does not match its filename")
        if manifest.get("architecture") != architecture:
            raise RuntimeError("archive package manifest architecture does not match its filename")
        if manifest.get("product_version") != match["version"]:
            raise RuntimeError("archive package manifest version does not match its filename")
        for child in sorted(root.iterdir(), key=lambda path: path.name):
            if child.is_dir() and not child.is_symlink():
                shutil.copytree(child, temporary / child.name, symlinks=True)
            else:
                shutil.copy2(child, temporary / child.name, follow_symlinks=False)
        for name, mode in modes.items():
            path = temporary / name
            if not path.is_symlink() and path.is_file():
                path.chmod(mode)
        if gbm_backend is not None:
            backend = temporary / linux_runtime.GBM_BACKEND
            backend.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(gbm_backend, backend)
            backend.chmod(0o755)
        linux_runtime.apply_runpaths(temporary)
        launcher_name = manifest.get("launcher")
        if not isinstance(launcher_name, str):
            raise TypeError("archive package manifest has no launcher")
        if product == "helium" and launcher_name == "helium-wrapper":
            launcher_text = HELIUM_LAUNCHER
        elif product == "chromium" and launcher_name == "chromium":
            launcher_text = LAUNCHER
        else:
            raise RuntimeError(f"unsupported launcher {launcher_name!r} for product {product!r}")
        launcher = temporary / launcher_name
        launcher.write_text(launcher_text, encoding="utf-8")
        launcher.chmod(0o755)
        for entry in manifest["files"]:
            mode = entry.get("mode")
            if not isinstance(mode, str):
                continue
            path = temporary / entry["path"]
            if path.is_file() and not path.is_symlink():
                path.chmod(int(mode, 8))
        executable = manifest.get("executable")
        if not isinstance(executable, str):
            raise TypeError("archive package manifest has no executable")
        browser = linux_runtime.inspect_elf(temporary / executable, temporary)
        audit = linux_runtime.audit_tree(
            temporary,
            architecture,
            gnu_runtime_allowed=linux_runtime.graphics_gnu_allowlist(temporary),
        )
        archive_root = archive_name(str(manifest["product_version"]), target_revision, architecture, product)
        audit["root"] = archive_root
        files = sorted(
            (path for path in temporary.rglob("*") if path.is_file() and path.name != "package-manifest.json"),
            key=lambda path: path.relative_to(temporary).as_posix(),
        )
        updated: JsonObject = {
            **manifest,
            "host_requirements": sorted(HOST_LIBRARIES & set(browser.needed)),
            "bundled_libraries": sorted(
                path.name for path in (temporary / "lib").iterdir() if path.is_file() and is_elf(path)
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
        manifest_path = temporary / "package-manifest.json"
        manifest_path.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
        manifest_path.chmod(0o644)
        archive, checksum = archive_package(
            temporary,
            archive_root,
            artifacts,
            lambda path: verify_archive(path, archive_root, updated),
        )
        if output.exists():
            shutil.rmtree(output)
        os.replace(temporary, output)
        print(f"package: repacked {source.name} as {archive.name} ({checksum})")
        return archive
    finally:
        shutil.rmtree(extraction, ignore_errors=True)
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)


def package_symbols(stage: Path, manifest: JsonObject, archive_root: str, artifacts: Path) -> JsonObject:
    symbols = stage.with_name(f"{stage.name}-symbols")
    for entry in manifest["symbols"]:
        path = symbols / entry["path"]
        if not path.is_file() or digest(path) != entry["sha256"]:
            raise RuntimeError(f"staged symbols are missing or changed: {entry['path']}")
    archive, _ = archive_package(symbols, f"{archive_root}.symbols", artifacts, lambda path: None)
    return {"archive": archive.name, "size": archive.stat().st_size, "sha256": digest(archive), "files": manifest["symbols"]}


def add_notices(package: Path, archive_root: str, artifacts: Path, desktop: linux_product.Desktop) -> JsonObject:
    root = linux_product.config_root()
    assert desktop.notices is not None
    inputs = release_notices.Inputs(
        root=root,
        work=Path(os.environ.get("CHROMIUM_WORK_ROOT", "/work")),
        producer_tree=Path(os.environ.get("CHROMIUM_PRODUCER_TREE", "/producer/tree.tar")),
        product=linux_product.resolve(desktop.name, os.environ.get("CHROMIUM_ARCH", "amd64"), linux_product.WORKSTATION_PROFILE),
    )
    if not inputs.producer_tree.is_file():
        raise RuntimeError(f"missing {inputs.producer_tree}; package this profile with chromium-build, which supplies the repository tree")
    return release_notices.add_notices(
        package, archive_root, root / desktop.notices, inputs,
        lambda tree, name: archive_package(tree, name, artifacts, lambda path: None)[0],
    )


def package_helium(stage: Path, output: Path, artifacts: Path, desktop: linux_product.Desktop | None = None) -> None:
    desktop = desktop or linux_product.desktop("helium", "helium-wayland-release")
    assert desktop is not None
    if desktop.name == "helium":
        version, revision, architecture = product_identity()
    else:
        product = linux_product.resolve(desktop.name, os.environ.get("CHROMIUM_ARCH", "amd64"), "chromium-wayland-release")
        revision = desktop.package_revision or json.loads(product.inputs_lock.read_text(encoding="utf-8"))["chromium"]["package_revision"]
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
        if desktop.name == "helium":
            launcher_text = HELIUM_LAUNCHER
        else:
            launcher_text = SYSTEM_MESA_LAUNCHER if desktop.system_mesa else LAUNCHER
        launcher.write_text(launcher_text, encoding="utf-8")
        linux_runtime.apply_runpaths(temporary)
        archive_root = archive_name(version, revision, architecture, desktop.archive)
        source = add_notices(temporary, archive_root, artifacts, desktop) if desktop.notices else None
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
            system_libraries=frozenset({linux_runtime.SYSTEM_GBM}) if desktop.system_mesa else frozenset(),
        )
        browser = linux_runtime.inspect_elf(temporary / desktop.executable, temporary)
        host_libraries = HOST_LIBRARIES | ({linux_runtime.SYSTEM_GBM} if desktop.system_mesa else set())
        symbols = package_symbols(stage, manifest, archive_root, artifacts) if desktop.separate_symbols else None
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
            "host_requirements": sorted(host_libraries & set(browser.needed)),
            **({"system_graphics": list(linux_runtime.SYSTEM_GRAPHICS_LOADED)} if desktop.system_mesa else {}),
            "bundled_libraries": sorted(
                path.name for path in (temporary / "lib").iterdir() if path.is_file() and is_elf(path)
            ) if (temporary / "lib").is_dir() else [],
            "audit": audit,
            **({"symbols": symbols} if symbols else {}),
            **({"source": source} if source else {}),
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
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--stage", type=Path)
    source.add_argument("--repack", type=Path, metavar="ARCHIVE")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--product", choices=("chromium", "helium"), default=os.environ.get("CHROMIUM_PRODUCT", "chromium"))
    parser.add_argument("--artifacts", type=Path, default=Path(os.environ.get("CHROMIUM_ARTIFACTS_ROOT", "/work/artifacts")))
    parser.add_argument("--revision", type=int)
    parser.add_argument(
        "--gbm-backend",
        type=Path,
        metavar="DRI_GBM_SO",
        help="with --repack, add this dri_gbm.so, which must come from the archive's own Mesa build",
    )
    args = parser.parse_args()
    if args.gbm_backend is not None and args.repack is None:
        parser.error("--gbm-backend needs --repack")
    if args.repack is not None:
        repack_archive(args.repack, args.output, args.artifacts, args.revision, args.gbm_backend)
        return
    profile = os.environ.get("CHROMIUM_PROFILE", linux_product.DEFAULT_PROFILES[args.product])
    desktop = linux_product.desktop(args.product, profile)
    if desktop:
        package_helium(args.stage, args.output, args.artifacts, desktop)
    else:
        package_chromium(args.stage, args.output)


if __name__ == "__main__":
    main()
