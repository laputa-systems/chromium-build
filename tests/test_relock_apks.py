"""Relocking a builder package lock from a container's installed package set."""

import json
import tempfile
import unittest
from pathlib import Path

import lockcheck
import relock_apks

ROOT = Path(__file__).resolve().parents[1]
OLD = {
    "base_release": "3.24.2",
    "architecture": "amd64",
    "world": ["expat-dev=2.10.0-r0", "zstd=1.5.7-r2"],
    "resolved": ["busybox-1.37.0-r1", "expat-2.10.0-r0", "expat-dev-2.10.0-r0", "zstd-1.5.7-r2"],
    "manifest_sha256": "stale",
    "status": "resolved",
    "archives": {
        "expat-2.10.0-r0": {"url": "old-expat", "sha512": "a", "sha256": "b", "size": 1, "version": "2.10.0-r0"},
        "expat-dev-2.10.0-r0": {"url": "old-dev", "sha512": "a", "sha256": "b", "size": 1, "version": "2.10.0-r0"},
        "zstd-1.5.7-r2": {"url": "old-zstd", "sha512": "a", "sha256": "b", "size": 1, "version": "1.5.7-r2"},
    },
}
CAPTURE = {
    "base": ["busybox-1.37.0-r1", "musl-1.2.6-r3"],
    "installed": ["zstd-1.5.8-r0", "expat-dev-2.10.1-r0", "expat-2.10.1-r0", "busybox-1.37.0-r1", "musl-1.2.6-r3"],
}


def described(entry):
    return {"url": f"new/{entry}.apk", "sha512": "c", "sha256": "d", "size": 2, "version": relock_apks.split_entry(entry)[1]}


class RelockTests(unittest.TestCase):
    def test_entries_split_at_the_version_even_when_names_contain_digits(self):
        self.assertEqual(relock_apks.split_entry("clang22-libclang-22.1.3-r2"), ("clang22-libclang", "22.1.3-r2"))
        self.assertEqual(relock_apks.split_entry("gn-0_git20260924-r0"), ("gn", "0_git20260924-r0"))
        with self.assertRaises(ValueError):
            relock_apks.split_entry("not-an-entry")

    def test_a_lost_revision_is_replaced_and_the_lock_stays_internally_consistent(self):
        lock = relock_apks.relock(OLD, CAPTURE, described)
        self.assertEqual(lock["world"], ["expat-dev=2.10.1-r0", "zstd=1.5.8-r0"])
        self.assertEqual(lock["resolved"], sorted(CAPTURE["installed"]))
        self.assertEqual(sorted(lock["archives"]), ["expat-2.10.1-r0", "expat-dev-2.10.1-r0", "zstd-1.5.8-r0"])
        self.assertEqual(lock["archives"]["zstd-1.5.8-r0"]["url"], "new/zstd-1.5.8-r0.apk")
        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / "lock.json"
            lock_path.write_text(json.dumps(lock), encoding="utf-8")
            manifest = Path(directory) / "manifest.txt"
            manifest.write_text("\n".join(CAPTURE["installed"]) + "\n", encoding="utf-8")
            lockcheck.package_manifest(str(lock_path), str(manifest))

    def test_an_archive_the_lock_already_holds_is_not_fetched_again(self):
        capture = {"base": ["busybox-1.37.0-r1"], "installed": OLD["resolved"]}

        def refuse(entry):
            raise AssertionError(f"fetched {entry}")

        lock = relock_apks.relock(OLD, capture, refuse)
        self.assertEqual(lock["archives"], OLD["archives"])

    def test_a_world_package_missing_from_the_install_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "zstd: not installed"):
            relock_apks.relock(OLD, {"base": [], "installed": ["expat-dev-2.10.1-r0"]}, described)

    def test_container_output_is_split_into_the_base_and_installed_lists(self):
        output = "fetch noise\n#base\na-1-r0\nb-2-r1\n#installed\na-1-r0\nb-3-r0\n"
        self.assertEqual(relock_apks.parse_capture(output), {"base": ["a-1-r0", "b-2-r1"], "installed": ["a-1-r0", "b-3-r0"]})
        with self.assertRaises(ValueError):
            relock_apks.parse_capture("#base\na-1-r0\n")

    def test_the_builder_base_images_come_from_the_chromium_build_command(self):
        images = relock_apks.builder_base_images((ROOT / "chromium-build").read_text(encoding="utf-8"))
        self.assertEqual(set(images), {"amd64", "arm64"})
        self.assertTrue(all(image.startswith("alpine@sha256:") for image in images.values()))


if __name__ == "__main__":
    unittest.main()
