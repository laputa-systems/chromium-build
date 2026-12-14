"""Acquire the locked Kache pair and describe it to the native macOS backend.

Fetch installs the pair from the buildlib tool lock and records both executable
digests. Sealed phases only compare that record, the lock and the files.
"""

from __future__ import annotations

import hashlib
import json
import os
import pwd
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from macos_backend import (
    WorkLayout,
    atomic_json,
    atomic_write,
    command_output,
    command_path,
    fail,
    is_native_arm64_binary,
    is_within,
    read_json,
    sha256,
    validate_owned_path,
)

TOOL_LOCK_RELATIVE = Path(".github/tools.lock.json")
RECORD_NAME = "kache-macos.json"
TARGET = "aarch64-apple-darwin"
EXECUTABLES = ("kache", "kache-engine")
STORE_MAX_SIZE = "30GiB"
SOCKET_PATH_LIMIT = 103


def lock_pins(repo_root: Path) -> dict[str, Any]:
    tools = read_json(repo_root / TOOL_LOCK_RELATIVE, "tool lock").get("tools", {})
    entries = [tools.get(name) for name in EXECUTABLES]
    if not all(isinstance(entry, dict) for entry in entries):
        fail(f"{TOOL_LOCK_RELATIVE} does not pin both kache and kache-engine")
    tags = {entry.get("tag") for entry in entries}
    if len(tags) != 1:
        fail(f"{TOOL_LOCK_RELATIVE} pins kache and kache-engine from different releases: {sorted(map(str, tags))}")
    assets = {}
    for name, entry in zip(EXECUTABLES, entries, strict=True):
        asset = entry.get("assets", {}).get(TARGET)
        if not isinstance(asset, dict):
            fail(f"{TOOL_LOCK_RELATIVE} has no {TARGET} asset for {name}")
        assets[name] = asset
    return {"repository": entries[0].get("repository"), "tag": entries[0]["tag"], "assets": assets}


def runtime_directory(layout: WorkLayout) -> Path:
    """A short private directory outside the work root: Unix socket paths are limited."""

    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    directory = home / ".s" / f"kc-{hashlib.sha256(str(layout.root).encode()).hexdigest()[:12]}"
    if len(os.fsencode(directory / "daemon.sock")) > SOCKET_PATH_LIMIT:
        fail(f"the Kache socket path under {directory} is longer than {SOCKET_PATH_LIMIT} bytes")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    status = directory.lstat()
    if directory.is_symlink() or not directory.is_dir() or status.st_uid != os.getuid():
        fail(f"the Kache runtime directory must be a directory owned by this user: {directory}")
    directory.chmod(0o700)
    return directory


def child_environment(layout: WorkLayout, store: Path) -> dict[str, str]:
    """Environment that keeps Kache off ambient configuration, stores and daemons."""

    config = layout.cache / "compiler" / "kache.toml"
    content = f'[cache]\nlocal_max_size = "{STORE_MAX_SIZE}"\n'
    if not config.is_file() or config.read_text(encoding="utf-8") != content:
        atomic_write(config, content)
    return {
        "KACHE_CACHE_DIR": str(store),
        "KACHE_CONFIG": str(config),
        "KACHE_HOST_CONFIG": "",
        "KACHE_RUNTIME_DIR": str(runtime_directory(layout)),
    }


def _install(layout: WorkLayout, environment: Mapping[str, str]) -> Path:
    uv = command_path("uv", os.environ)
    if not uv:
        fail("uv is required to install the locked Kache pair")
    cache = layout.tools / "kache"
    if cache.is_symlink():
        fail(f"the Kache tool directory must not be a symlink: {cache}")
    if cache.exists():
        validate_owned_path(cache, layout.root, "Kache tool directory")
        shutil.rmtree(cache)
    child = dict(environment)
    child.update(
        {
            "UV_CACHE_DIR": str(layout.cache / "uv"),
            "UV_PROJECT_ENVIRONMENT": str(layout.tools / "buildlib-venv"),
            "UV_PYTHON_DOWNLOADS": "never",
        }
    )
    result = command_output(
        [
            uv, "run", "--project", str(layout.repo_root), "--frozen", "--no-dev", "--python", sys.executable,
            "python", "-m", "buildlib", "tools", "install", "kache",
            "--lock", str(layout.repo_root / TOOL_LOCK_RELATIVE), "--cache", str(cache), "--target", TARGET,
        ],
        env=child,
        cwd=layout.repo_root,
        timeout=600,
    )
    lines = result.stdout.split()
    if len(lines) != 1:
        fail(f"buildlib did not report one Kache program directory: {result.stdout!r}")
    return validate_owned_path(Path(lines[0]), layout.root, "Kache program directory")


def provision(layout: WorkLayout, environment: Mapping[str, str]) -> dict[str, Any]:
    if environment.get("NETWORK_MODE") != "fetch":
        fail("Kache can only be acquired by the fetch phase")
    layout.ensure()
    record_path = layout.metadata / RECORD_NAME
    record_path.unlink(missing_ok=True)
    pins = lock_pins(layout.repo_root)
    directory = _install(layout, environment)
    executables = {}
    versions = []
    for name in EXECUTABLES:
        path = directory / name
        if not path.is_file() or not os.access(path, os.X_OK):
            fail(f"the locked Kache release has no executable {name}")
        if not is_native_arm64_binary(path, environment):
            fail(f"the locked {name} is not a native arm64 executable")
        version = command_output([str(path), "--version"], env=environment).stdout.strip().splitlines()
        if not version:
            fail(f"the locked {name} reports no version")
        versions.append(version[0])
        executables[name] = {"path": str(path), "sha256": sha256(path)}
    if versions[0].split()[-1] != versions[1].split()[-1]:
        fail(f"the locked Kache pair disagrees on its version: {versions[0]!r} and {versions[1]!r}")
    record = {
        "schema": 1,
        "status": "complete",
        **pins,
        "directory": str(directory),
        "executables": executables,
        "version": versions[0],
    }
    atomic_json(record_path, record)
    return record


def installed(layout: WorkLayout) -> dict[str, Any]:
    """Return the fetched pair after proving it still is what the lock pinned."""

    record_path = layout.metadata / RECORD_NAME
    if not record_path.is_file():
        fail("Kache is not provisioned; run fetch with MACOS_COMPILER_CACHE=kache")
    record = read_json(record_path, "Kache acquisition record")
    pins = lock_pins(layout.repo_root)
    if record.get("status") != "complete" or any(record.get(key) != value for key, value in pins.items()):
        fail("the Kache tool lock changed since fetch; rerun fetch with MACOS_COMPILER_CACHE=kache")
    directory = validate_owned_path(Path(str(record.get("directory", ""))), layout.root, "Kache program directory")
    for name in EXECUTABLES:
        path = directory / name
        if path.is_symlink() or not path.is_file() or not os.access(path, os.X_OK):
            fail(f"the fetched {name} is missing or not executable: {path}; rerun fetch")
        if not is_within(path.resolve(), directory) or sha256(path) != record.get("executables", {}).get(name, {}).get("sha256"):
            fail(f"the fetched {name} is corrupt or from another release: {path}; rerun fetch")
    return record


def report_details(record: Mapping[str, Any]) -> str:
    return json.dumps(
        {
            "tag": record["tag"],
            "engine": record["executables"]["kache-engine"]["path"],
            "sha256": record["executables"]["kache"]["sha256"],
            "engine_sha256": record["executables"]["kache-engine"]["sha256"],
            "assets": record["assets"],
        },
        sort_keys=True,
    )
