#!/usr/bin/env python3
"""Validate the locked builder environment for Gate A."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import tempfile
from pathlib import Path

from script_support import ScriptFailure, atomic_write, fail_main, require_file, run


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            value.update(chunk)
    return value.hexdigest()


def loopback_only() -> bool:
    route = Path("/proc/net/route")
    if route.is_file() and any(line.split() and line.split()[0] != "lo" for line in route.read_text().splitlines()[1:]):
        return False
    ipv6 = Path("/proc/net/ipv6_route")
    return not ipv6.is_file() or not any(
        line.split() and line.split()[0] not in {"0" * 32, "0" * 31 + "1"}
        for line in ipv6.read_text().splitlines()
    )


def verify_host_runtime(arch: str) -> None:
    host_linker = os.environ.get("RUST_HOST_LINKER", "")
    glibc_loaders = sorted(str(path) for root in (Path("/lib"), Path("/lib64")) if root.is_dir() for path in root.glob("ld-linux*"))
    gnu_library_roots = sorted(str(path) for path in Path("/usr/lib").glob("*-linux-gnu"))
    if arch == "amd64":
        if glibc_loaders != ["/lib64/ld-linux-x86-64.so.2"]:
            raise ScriptFailure(f"build-only glibc loader is missing or unexpected: {glibc_loaders}")
        if host_linker != "/opt/chromium-build/scripts/rust-host-linker":
            raise ScriptFailure(f"RUST_HOST_LINKER is {host_linker!r}, expected the glibc host linker")
        return
    if glibc_loaders or gnu_library_roots or Path("/opt/chromium-glibc").exists():
        raise ScriptFailure(f"{arch} builder carries a glibc runtime: {glibc_loaders + gnu_library_roots}")
    if host_linker:
        raise ScriptFailure(f"RUST_HOST_LINKER must be unset on {arch}, got {host_linker!r}")


def verify_kache_hit(kache: Path, cc: str, cxx: str) -> None:
    with tempfile.TemporaryDirectory(prefix="chromium-kache-gate-a-") as directory:
        probe = Path(directory)
        for compiler, suffix in ((cc, "c"), (cxx, "cc")):
            source = probe / f"probe.{suffix}"
            output = probe / f"probe-{suffix}.o"
            depfile = output.with_suffix(".d")
            source.write_text("int chromium_kache_probe(void) { return 153; }\n", encoding="utf-8")
            command = [compiler, "-MD", "-MF", str(depfile), "-c", str(source), "-o", str(output)]
            run(command)
            expected = (digest(output), digest(depfile))
            output.unlink()
            depfile.unlink()
            run([str(kache), *command])
            output.unlink()
            depfile.unlink()
            stats = [str(kache), "stats", "--json"]
            before = json.loads(run(stats, capture_output=True).stdout)["local_hits"]
            run([str(kache), *command])
            after = json.loads(run(stats, capture_output=True).stdout)["local_hits"]
            if after <= before or (digest(output), digest(depfile)) != expected:
                raise ScriptFailure(f"kache did not restore the selected {suffix} compiler's object and depfile")


def main() -> None:
    root = Path(os.environ.get("CHROMIUM_BUILD_ROOT", "/opt/chromium-build"))
    work = Path(os.environ.get("CHROMIUM_WORK_ROOT", "/work"))
    metadata = Path(os.environ.get("CHROMIUM_METADATA_ROOT", work / "metadata"))
    arch = os.environ.get("CHROMIUM_ARCH", "arm64")
    lock_path = Path(os.environ.get("INPUTS_LOCK", root / "config/inputs.lock"))
    stage = Path(os.environ.get("STAGE_ROOT", work / "stage"))
    if arch not in {"amd64", "arm64"}:
        raise ScriptFailure(f"unsupported architecture {arch}")
    lock = json.loads(require_file(lock_path).read_text(encoding="utf-8"))
    expected_linux = lock["toolchain"]["architectures"][arch]["linux_arch"]
    actual_linux = platform.machine()
    if actual_linux != expected_linux:
        raise ScriptFailure(f"container architecture is {actual_linux}, expected {expected_linux}")
    image_digest = os.environ.get("BUILDER_IMAGE_DIGEST", "").strip()
    if not image_digest:
        image_digest = (metadata / "image-digest").read_text(encoding="utf-8").strip() if (metadata / "image-digest").is_file() else ""
    if not image_digest.startswith("sha256:") or len(image_digest) != 71:
        raise ScriptFailure("builder image digest is not recorded as sha256")
    if os.environ.get("NETWORK_MODE", "none") != "none":
        raise ScriptFailure("Gate A requires NETWORK_MODE=none")
    if not loopback_only():
        raise ScriptFailure("non-loopback route is present")
    for stamp in (metadata / "source-complete.stamp", metadata / "fetch-complete.stamp"):
        require_file(stamp, f"missing {stamp}")
    source_report = json.loads(require_file(metadata / "source-inputs.json").read_text(encoding="utf-8"))
    fetch_report = json.loads(require_file(metadata / "fetch-inputs.json").read_text(encoding="utf-8"))
    product = os.environ.get("CHROMIUM_PRODUCT", "chromium")
    if fetch_report.get("product", "chromium") != product:
        raise ScriptFailure(f"fetch-inputs.json belongs to product {fetch_report.get('product')}, not {product}")
    if source_report.get("product", "chromium") != product:
        raise ScriptFailure(f"source-inputs.json belongs to product {source_report.get('product')}, not {product}")
    expected_identity = lock["source_identity"]
    if source_report.get("status") != "complete" or any(source_report.get(key) != expected_identity[key] for key in ("schema", "chromium_version", "devtools_revision")):
        raise ScriptFailure("source-inputs.json does not match the source lock")
    if fetch_report.get("status") != "complete" or fetch_report.get("chromium_version") != lock["chromium"]["version"]:
        raise ScriptFailure("fetch-inputs.json does not match the input lock")
    chromium = next((item for item in fetch_report.get("entries", []) if item.get("name") == "chromium"), None)
    if chromium is None or chromium.get("sha512") != lock["chromium"]["archive_sha512"]:
        raise ScriptFailure("source archive digest does not match input lock")

    toolchain = lock["toolchain"]
    arch_toolchain = toolchain["architectures"][arch]
    llvm_root = Path(toolchain["root"])
    if toolchain.get("distribution") not in {"chromium-clang", "laputa-llvm-musl"} or llvm_root != Path("/opt/chromium-llvm"):
        raise ScriptFailure("toolchain is not the locked Clang distribution")
    for variable in ("CC", "CXX", "AR", "RANLIB", "NM", "STRIP", "OBJCOPY", "BUILD_CC", "BUILD_CXX", "BUILD_AR", "BUILD_RANLIB", "BUILD_NM", "BUILD_STRIP", "BUILD_OBJCOPY"):
        value = os.environ.get(variable, "")
        if not value or not Path(value).is_file() or not str(Path(value)).startswith(f"{llvm_root}/"):
            raise ScriptFailure(f"{variable} is unset or outside {llvm_root}")
        resolved = Path(os.path.realpath(value))
        if not str(resolved).startswith(f"{llvm_root}/"):
            raise ScriptFailure(f"{variable} resolves outside {llvm_root}: {resolved}")
    cc = os.environ["CC"]
    version = arch_toolchain.get("version", toolchain["version"])
    if version not in run([cc, "--version"], capture_output=True).stdout:
        raise ScriptFailure(f"clang version is not {version}")
    if run([cc, "-dumpmachine"], capture_output=True).stdout.strip() != arch_toolchain["target_triple"]:
        raise ScriptFailure("compiler target does not match the lock")
    for tool in ("clang", "clang++", "ld.lld", "llvm-ar", "llvm-ranlib", "llvm-nm", "llvm-strip", "llvm-objcopy"):
        require_file(llvm_root / "bin" / tool, f"missing toolchain tool {tool}")
    ninja = Path("/usr/local/bin/ninja")
    require_file(ninja, "missing /usr/local/bin/ninja")
    if run([str(ninja), "--version"], capture_output=True).stdout.strip() != "1.13.2":
        raise ScriptFailure("Ninja is not the locked Alpine version")
    lld_version = arch_toolchain.get("lld_version", toolchain.get("lld_version", version))
    if lld_version not in run([str(llvm_root / "bin/ld.lld"), "--version"], capture_output=True).stdout:
        raise ScriptFailure("LLD version is not locked")
    config_hashes = []
    for name in ("clang.cfg", "clang++.cfg"):
        path = require_file(llvm_root / "bin" / name)
        config_hashes.append(f"{digest(path)}  {path}")
    expected_hashes = tuple(arch_toolchain.get(key, toolchain[key]) for key in ("clang_cfg_sha256", "clangxx_cfg_sha256"))
    if tuple(line.split()[0] for line in config_hashes) != expected_hashes:
        raise ScriptFailure("Clang config hash differs from lock")
    atomic_write(metadata / "toolchain-config-sha256", "\n".join(config_hashes) + "\n")
    atomic_write(metadata / "toolchain-configs", "".join((llvm_root / "bin" / name).read_text(encoding="utf-8") for name in ("clang.cfg", "clang++.cfg")))
    if (llvm_root / "cr_build_revision").read_text(encoding="utf-8").strip() != arch_toolchain["revision"]:
        raise ScriptFailure("Clang revision stamp differs from the lock")
    if not (work / "src/buildtools/third_party/libc++/__config_site").is_file():
        raise ScriptFailure("prepared Chromium libc++ configuration is missing")
    resource_dir = Path(run([cc, "-print-resource-dir"], capture_output=True).stdout.strip())
    if not str(resource_dir).startswith(f"{llvm_root}/lib/clang/") or not (resource_dir / "include").is_dir():
        raise ScriptFailure("Clang resource directory is outside the locked toolchain")
    if not (resource_dir / f"lib/{arch_toolchain['target_triple']}/libclang_rt.builtins.a").is_file():
        raise ScriptFailure("missing compiler-rt builtins for the musl target")
    if not (resource_dir / f"lib/linux/libclang_rt.builtins-{expected_linux}.a").is_file():
        raise ScriptFailure("missing Chromium GN compiler-rt builtins path")
    verify_host_runtime(arch)
    kache = require_file(Path("/opt/kache/kache"), "missing pinned kache")
    engine = require_file(kache.with_name("kache-engine"), "missing pinned kache engine")
    budget = os.environ.get("KACHE_MAX_SIZE", "")
    size = budget.removesuffix("GiB")
    if (
        os.environ.get("KACHE_CACHE_DIR") != "/kache"
        or not budget.endswith("GiB")
        or not size.isdecimal()
        or int(size) < 10
    ):
        raise ScriptFailure("kache directory or size policy is invalid")
    for executable in (kache, engine):
        segments = run(["readelf", "-lW", str(executable)], capture_output=True).stdout
        dynamic = run(["readelf", "-dW", str(executable)], capture_output=True).stdout
        if "INTERP" in segments or "(NEEDED)" in dynamic:
            raise ScriptFailure(f"{executable.name} is not a static builder tool")
    verify_kache_hit(kache, cc, os.environ["CXX"])
    atomic_write(metadata / "kache-builder-tools", f"kache={digest(kache)}\nkache-engine={digest(engine)}\n")
    package_lock = Path(os.environ.get("PACKAGE_LOCK", root / f"config/packages.{arch}.lock"))
    package_manifest = Path(os.environ.get("APK_MANIFEST", metadata / f"packages.{arch}.txt"))
    run(["python3", str(root / "scripts/lockcheck.py"), "packages", str(package_lock), str(package_manifest)])
    run(["python3", str(root / "scripts/lockcheck.py"), "environment", str(lock_path), os.environ.get("ENVIRONMENT_METADATA", str(metadata / "environment.json")), arch])
    policy = Path(os.environ.get("SYSTEM_LIBRARY_POLICY", root / "config/system-library-preflight.schema.json"))
    preflight = Path(os.environ.get("SYSTEM_LIBRARY_PREFLIGHT", metadata / "system-library-preflight.json"))
    run(["python3", str(root / "scripts/lockcheck.py"), "preflight", str(policy), str(preflight), str(policy), str(package_lock)])
    if stage.exists() and any("kache" in path.parts or path.name == "kache-engine" for path in stage.rglob("*")):
        raise ScriptFailure("kache executable or cache data is eligible for staging")
    atomic_write(metadata / "kache-license", "Apache-2.0\n")
    atomic_write(metadata / "kache-runtime-classification", "builder-only\n")
    atomic_write(metadata / "gate-a-image-digest", image_digest + "\n")
    atomic_write(metadata / "gate-a-summary", f"architecture={arch}\nlinux_arch={actual_linux}\ntoolchain={llvm_root}\ntoolchain_sha256={arch_toolchain['archive_sha256']}\nkache_volume={os.environ.get('KACHE_VOLUME', f'ungoogled-chromium-153-kache-{arch}')}\nnetwork=none\n")
    print(f"Gate A: environment identity passed for {arch}")


if __name__ == "__main__":
    raise SystemExit(fail_main("Gate A", main))
