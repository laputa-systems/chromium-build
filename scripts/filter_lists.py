#!/usr/bin/env python3
"""Keep only ad-block filter lists whose licence config/filter-lists.json records and allows.

`prune` edits an unpacked filter tree: it removes the excluded lists from the files, the catalog and the
manifest, and stops on a list the policy does not know, a licence it does not allow, or a list header that no
longer states the recorded licence. `check` makes the same demands of a tree without changing it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from script_support import JsonObject, ScriptFailure, fail_main

CATALOG = "assets/assets.json"
LIST = "assets/filters/{}.txt"
HEADER_LINES = 120


def licence_ids(expression: str) -> list[str]:
    return re.split(r" (?:AND|OR) ", expression)


def catalog_lists(catalog: JsonObject) -> dict[str, JsonObject]:
    lists = {}
    for name, entry in catalog.items():
        if entry["content"] != "filters":
            continue
        if LIST.format(name) not in entry["contentURL"]:
            raise ScriptFailure(f"filter list {name} is in the catalog but not bundled")
        lists[name] = entry
    return lists


def check_policy(policy: JsonObject) -> None:
    if both := sorted(set(policy["excluded"]) & set(policy["lists"])):
        raise ScriptFailure(f"filter lists {both} are both excluded and listed")
    for name, entry in policy["lists"].items():
        if refused := sorted(set(licence_ids(entry["license"])) - set(policy["allowed_licenses"])):
            raise ScriptFailure(f"filter list {name}: licence {refused} is not allowed")
        if not entry["texts"]:
            raise ScriptFailure(f"filter list {name} has no licence text")
        if not entry.get("states") and not entry.get("evidence"):
            raise ScriptFailure(f"filter list {name} records no evidence for its licence")


def check_catalog(catalog: JsonObject, policy: JsonObject) -> dict[str, JsonObject]:
    check_policy(policy)
    lists = catalog_lists(catalog)
    if excluded := sorted(set(lists) & set(policy["excluded"])):
        raise ScriptFailure(f"excluded filter lists {excluded} are still in the catalog")
    if unknown := sorted(set(lists) - set(policy["lists"])):
        raise ScriptFailure(f"filter lists {unknown} have no licence in config/filter-lists.json")
    if stale := sorted(set(policy["lists"]) - set(lists)):
        raise ScriptFailure(f"config/filter-lists.json names filter lists {stale} that are not bundled")
    return lists


def check(filters: Path, policy: JsonObject) -> dict[str, JsonObject]:
    catalog = json.loads((filters / CATALOG).read_text(encoding="utf-8"))
    lists = check_catalog(catalog, policy)
    expected = {LIST.format(name) for name in lists}
    manifest = json.loads((filters / "manifest.json").read_text(encoding="utf-8"))
    recorded = {name for name in manifest["files"] if name.startswith("assets/filters/")}
    present = {path.relative_to(filters).as_posix() for path in (filters / "assets/filters").iterdir()}
    if not expected == recorded == present:
        raise ScriptFailure(f"filter lists differ between catalog, manifest and files: {sorted((expected ^ recorded) | (expected ^ present))}")
    for name, digest in manifest["files"].items():
        if hashlib.sha256((filters / name).read_bytes()).hexdigest() != digest:
            raise ScriptFailure(f"{name} does not match the filter manifest")
    for name, entry in policy["lists"].items():
        if states := entry.get("states"):
            header = (filters / LIST.format(name)).read_text(encoding="utf-8").splitlines()[:HEADER_LINES]
            if states not in "\n".join(header):
                raise ScriptFailure(f"filter list {name} no longer states {states!r}; review its licence")
    return lists


def prune(filters: Path, policy: JsonObject) -> dict[str, JsonObject]:
    catalog_path = filters / CATALOG
    manifest_path = filters / "manifest.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    remove = sorted(set(catalog) & set(policy["excluded"]))
    if remove:
        for name in remove:
            del catalog[name]
            del manifest["files"][LIST.format(name)]
            (filters / LIST.format(name)).unlink()
        catalog_path.write_text(json.dumps(catalog, indent="\t", ensure_ascii=False) + "\n", encoding="utf-8")
        manifest["files"][CATALOG] = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")
    return check(filters, policy)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prune", "check"))
    parser.add_argument("--filters", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    args = parser.parse_args()
    policy = json.loads(args.policy.read_text(encoding="utf-8"))
    lists = (prune if args.command == "prune" else check)(args.filters, policy)
    print(f"filter lists: {len(lists)} kept, each with an allowed licence; {len(policy['excluded'])} excluded")


if __name__ == "__main__":
    raise SystemExit(fail_main("Filter lists", main))
