#!/usr/bin/env python3
"""Resolve Linux product defaults and lock paths."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from script_support import JsonObject, ScriptFailure

PRODUCTS = ("chromium",)
APPLIANCE_PROFILE = "chromium-wayland-release"
WORKSTATION_PROFILE = "chromium-desktop-release"
WORKSTATION_ARCHIVE = "chromium-desktop"
PREBUILT_ADBLOCK_ENGINE = (
    "resources/helium_adblock/engine/engine.bin",
    "resources/helium_adblock/engine/generation.json",
)
CHROMIUM_DESKTOP_PROFILES = (APPLIANCE_PROFILE, WORKSTATION_PROFILE)
PROFILES = ("headless-debug", "headless-release", *CHROMIUM_DESKTOP_PROFILES)
DEFAULT_PROFILE = "headless-debug"
INPUTS_LOCK = "config/inputs.lock"
PATCH_INVENTORY = "config/patch-inventory.json"
PATCH_DISPOSITION = "config/patch-disposition.json"
SYSTEM_LIBRARY_POLICY = "config/system-library-preflight.schema.json"
EXECUTABLE = "chrome"
TARGET = "//chrome:chrome"


@dataclass(frozen=True)
class Desktop:
    name: str
    executable: str
    launcher: str
    crashpad: str
    desktop_entry: str
    icon: str
    browser_prefix: str
    fixture: str
    inputs: str
    archive: str
    package_revision: int | None = None
    system_mesa: bool = False
    separate_symbols: bool = False
    extra_required: tuple[str, ...] = ()
    notices: str | None = None


def desktop(product: str, profile: str) -> Desktop | None:
    if product == "chromium" and profile == APPLIANCE_PROFILE:
        return Desktop("chromium", "chrome", "chromium", "chrome_crashpad_handler", "chromium.desktop", "chromium.png", "Chrome", "desktop-fast.html", "config/inputs.lock", "chromium")
    if product == "chromium" and profile == WORKSTATION_PROFILE:
        return Desktop("chromium", "chrome", "chromium", "chrome_crashpad_handler", "chromium.desktop", "chromium.png", "Chrome", "desktop-fast.html", "config/inputs.lock", WORKSTATION_ARCHIVE, 3, system_mesa=True, separate_symbols=True, extra_required=PREBUILT_ADBLOCK_ENGINE, notices="config/workstation-notices.json")
    return None


def archive_desktop(name: str) -> Desktop | None:
    """Return the desktop whose package archive has this file name."""
    if name.startswith(f"{WORKSTATION_ARCHIVE}-"):
        return desktop("chromium", WORKSTATION_PROFILE)
    return desktop(name.partition("-")[0], APPLIANCE_PROFILE)


@dataclass(frozen=True)
class Product:
    name: str
    arch: str
    profile: str
    chromium_version: str
    image: str
    work_volume: str
    cache_volume: str
    inputs_lock: Path
    package_lock: Path
    patch_inventory: Path
    patch_disposition: Path
    policy: Path
    executable: str
    target: str


def config_root() -> Path:
    return Path(os.environ.get("CHROMIUM_BUILD_ROOT", "/opt/chromium-build"))


def validate(product: str, platform: str, arch: str, profile: str | None) -> tuple[str, str]:
    if product not in PRODUCTS:
        raise ScriptFailure(f"unknown product {product}")
    if platform not in {"linux", "macos"}:
        raise ScriptFailure(f"unsupported platform {platform}")
    if arch == "aarch64":
        arch = "arm64"
    if arch not in {"arm64", "amd64"}:
        raise ScriptFailure(f"unsupported architecture {arch}")
    profile = profile or DEFAULT_PROFILE
    if profile not in PROFILES:
        raise ScriptFailure(
            f"profile {profile} is not valid for product {product}; "
            f"expected one of {', '.join(PROFILES)}"
        )
    if arch == "arm64" and profile not in CHROMIUM_DESKTOP_PROFILES and platform == "linux":
        raise ScriptFailure(f"profile {profile} supports amd64 only")
    return arch, profile


def resolve(product: str, arch: str, profile: str | None = None, root: Path | None = None) -> Product:
    arch, profile = validate(product, "linux", arch, profile)
    root = root or config_root()
    inputs_lock = root / INPUTS_LOCK
    if not inputs_lock.is_file():
        raise ScriptFailure(
            f"missing {inputs_lock}; product {product} locks are not installed"
        )
    lock = json.loads(inputs_lock.read_text(encoding="utf-8"))
    chromium_version = lock["chromium"]["version"]
    major = chromium_version.split(".")[0]
    is_desktop = profile in CHROMIUM_DESKTOP_PROFILES
    variant = "-desktop" if profile == WORKSTATION_PROFILE else ""
    image = os.environ.get("CHROMIUM_BUILDER_IMAGE") or f"ungoogled-chromium{variant}-builder:{chromium_version}-{arch}"
    work_volume = os.environ.get("CHROMIUM_WORK_VOLUME") or f"ungoogled-chromium-{major}{variant}-work-{arch}"
    cache_volume = os.environ.get("CHROMIUM_CACHE_VOLUME") or f"ungoogled-chromium-{major if is_desktop else 153}-ccache-{arch}"
    package_lock = root / (f"config/packages.wayland.{arch}.lock" if is_desktop else f"config/packages.{arch}.lock")
    return Product(
        name=product,
        arch=arch,
        profile=profile,
        chromium_version=chromium_version,
        image=image,
        work_volume=work_volume,
        cache_volume=cache_volume,
        inputs_lock=inputs_lock,
        package_lock=package_lock,
        patch_inventory=root / PATCH_INVENTORY,
        patch_disposition=root / PATCH_DISPOSITION,
        policy=root / SYSTEM_LIBRARY_POLICY,
        executable=EXECUTABLE,
        target=TARGET,
    )


def package_world(path: Path) -> list[str]:
    if not path.is_file():
        raise ScriptFailure(f"missing package lock {path}")
    lock = json.loads(path.read_text(encoding="utf-8"))
    if lock.get("status") not in (None, "resolved"):
        raise ScriptFailure(f"{path}: package lock is not resolved")
    world = lock.get("world")
    if not isinstance(world, list) or not world:
        raise ScriptFailure(f"{path}: world list is empty")
    tokens: list[str] = []
    for token in world:
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9+._-]+=[A-Za-z0-9._-]+", token):
            raise ScriptFailure(f"{path}: invalid package token {token!r}")
        tokens.append(token)
    return tokens


def runtime_sources(product: Product, lock: JsonObject, notices: JsonObject) -> JsonObject:
    sources = lock.get("runtime_sources", {}).get(product.arch, {}).copy()
    if product.arch == "arm64" and product.profile == WORKSTATION_PROFILE:
        sources.update(lock["workstation_runtime_sources"][product.arch])
        sources["alsa"] = notices["source_inputs"]["alsa-lib-1.2.15.3.tar.bz2"]
        sources["eudev"] = notices["source_inputs"]["eudev-3.2.14.tar.gz"]
    return sources


def resolve_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--product", required=True)
    parser.add_argument("--arch", required=True)
    parser.add_argument("--profile")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--package-world", action="store_true")
    parser.add_argument("--runtime-sources", action="store_true")
    args = parser.parse_args(argv)
    try:
        product = resolve(args.product, args.arch, args.profile, args.root)
        if args.package_world:
            print(" ".join(package_world(product.package_lock)))
            return 0
        if args.runtime_sources:
            lock = json.loads(product.inputs_lock.read_text(encoding="utf-8"))
            desktop_config = desktop(product.name, product.profile)
            notices = {}
            if product.arch == "arm64" and desktop_config and desktop_config.notices:
                notices = json.loads(((args.root or config_root()) / desktop_config.notices).read_text(encoding="utf-8"))
            sources = runtime_sources(product, lock, notices)
            for name, item in sorted(sources.items()):
                for key in ("url", "sha512", "size"):
                    if key not in item:
                        raise ScriptFailure(f"{product.inputs_lock}: runtime source {name} has no {key}")
                print(f"{name}\t{item['url']}\t{item['sha512']}\t{item['size']}")
            return 0
    except ScriptFailure as error:
        print(f"linux_product: {error}", file=sys.stderr)
        return 1
    fields = {
        "product": product.name,
        "chromium_version": product.chromium_version,
        "architecture": product.arch,
        "profile": product.profile,
        "image": product.image,
        "work_volume": product.work_volume,
        "cache_volume": product.cache_volume,
        "inputs_lock": str(product.inputs_lock),
        "package_lock": str(product.package_lock),
        "patch_inventory": str(product.patch_inventory),
        "patch_disposition": str(product.patch_disposition),
        "policy": str(product.policy),
        "executable": product.executable,
        "target": product.target,
    }
    for name, value in fields.items():
        print(f"{name}\t{value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(resolve_main(sys.argv[1:]))
