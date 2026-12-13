"""Static headless provenance, linker-trace binding, and retained-link contracts."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import static_package_helpers
from script_support import ScriptFailure

ROOT = Path(__file__).resolve().parents[1]


def load_script(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PACKAGE = load_script("package_runtime", ROOT / "scripts/package-runtime.py")
BUILD = load_script("build_static_headless", ROOT / "scripts/build-static-headless.py")
LOCK = json.loads((ROOT / "config/inputs.lock").read_text(encoding="utf-8"))
CLANG_SHA256 = LOCK["toolchain"]["architectures"]["amd64"]["archive_sha256"]
S2_PROFILE_SHA256 = hashlib.sha256(
    static_package_helpers.static_headless_profile(ROOT, LOCK, "s2").encode()
).hexdigest()
S3_PROFILE_SHA256 = hashlib.sha256(
    static_package_helpers.static_headless_profile(ROOT, LOCK, "s3").encode()
).hexdigest()

VALID_TRACE = """\
/opt/static-musl/usr/lib/rcrt1.o
/opt/static-musl/usr/lib/crti.o
/opt/chromium-llvm/lib/clang/24/lib/x86_64-unknown-linux-musl/clang_rt.crtbegin.o
obj/headless/headless_shell/headless_shell.o
obj/headless/headless_shell/headless_shell_main.o
/opt/static-musl/usr/lib/libc.a(exit.lo)
/opt/chromium-llvm/lib/clang/24/lib/x86_64-unknown-linux-musl/clang_rt.crtend.o
/opt/static-musl/usr/lib/crtn.o
"""

PROBE_TRACE = """\
/opt/static-musl/usr/lib/rcrt1.o
/opt/chromium-llvm/lib/clang/24/lib/x86_64-unknown-linux-musl/clang_rt.crtbegin.o
obj/base/scoped_fd_link_smoke/scoped_fd_link_smoke.o
/opt/static-musl/usr/lib/libc.a(exit.lo)
"""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def valid_provenance(binary: Path, trace: Path, *, slice_name: str = "s2") -> dict[str, object]:
    return {
        "schema": 1,
        "slice": slice_name,
        "producer_revision": "a" * 40,
        "builder_image": "sha256:" + "b" * 64,
        "musl_image": static_package_helpers.MUSL_IMAGE,
        "clang_sha256": CLANG_SHA256,
        "source_receipt_sha256": "c" * 64,
        "profile_sha256": S2_PROFILE_SHA256 if slice_name == "s2" else S3_PROFILE_SHA256,
        "executable_sha256": sha256_bytes(binary.read_bytes()),
        "trace_sha256": sha256_bytes(trace.read_bytes()),
    }


class StaticHeadlessPackagingProvenanceTest(unittest.TestCase):
    def test_accepts_complete_verified_receipt_and_headless_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(VALID_TRACE, encoding="utf-8")
            receipt = valid_provenance(binary, trace, slice_name="s2")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BUILDER_IMAGE_DIGEST", None)
                verified = PACKAGE.verify_static_headless_provenance(receipt, binary, trace, ROOT)
            self.assertEqual(verified, receipt)

    def test_refuses_three_field_probe_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"scoped-fd-probe")
            trace.write_text(PROBE_TRACE, encoding="utf-8")
            three_field = {
                "slice": "s3",
                "executable_sha256": sha256_bytes(binary.read_bytes()),
                "trace_sha256": sha256_bytes(trace.read_bytes()),
            }
            with self.assertRaisesRegex(RuntimeError, "schema 1"):
                PACKAGE.verify_static_headless_provenance(three_field, binary, trace, ROOT)

    def test_refuses_scoped_fd_probe_trace_even_with_complete_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"scoped-fd-probe")
            trace.write_text(PROBE_TRACE, encoding="utf-8")
            receipt = valid_provenance(binary, trace, slice_name="s2")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BUILDER_IMAGE_DIGEST", None)
                with self.assertRaisesRegex(RuntimeError, "does not bind headless_shell"):
                    PACKAGE.verify_static_headless_provenance(receipt, binary, trace, ROOT)

    def test_refuses_missing_or_mismatched_provenance_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(VALID_TRACE, encoding="utf-8")
            base = valid_provenance(binary, trace, slice_name="s2")
            cases = [
                ("producer_revision", "0a098d6", "producer_revision"),
                ("builder_image", "not-a-digest", "builder_image"),
                ("musl_image", "ghcr.io/joshuarli/musl-toolchain@sha256:" + "0" * 64, "musl_image"),
                ("clang_sha256", "0" * 64, "clang_sha256"),
                ("source_receipt_sha256", None, "source_receipt_sha256"),
                ("profile_sha256", S3_PROFILE_SHA256, "profile_sha256"),
            ]
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BUILDER_IMAGE_DIGEST", None)
                for field, bad_value, pattern in cases:
                    with self.subTest(field=field):
                        mutated = dict(base)
                        if bad_value is None:
                            mutated.pop(field)
                        else:
                            mutated[field] = bad_value
                        with self.assertRaisesRegex(RuntimeError, pattern):
                            PACKAGE.verify_static_headless_provenance(mutated, binary, trace, ROOT)

    def test_refuses_trace_with_shared_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(VALID_TRACE + "/usr/lib/libexpat.so.1\n", encoding="utf-8")
            receipt = valid_provenance(binary, trace, slice_name="s2")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BUILDER_IMAGE_DIGEST", None)
                with self.assertRaisesRegex(RuntimeError, "shared library"):
                    PACKAGE.verify_static_headless_provenance(receipt, binary, trace, ROOT)


class StaticHeadlessRetainedLinkTest(unittest.TestCase):
    def test_reuse_preserves_original_producer_revision_when_identities_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            receipt_path = root / "provenance.json"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(VALID_TRACE, encoding="utf-8")
            original = valid_provenance(binary, trace, slice_name="s2")
            original["producer_revision"] = "1" * 40
            original["duration_seconds"] = 42.5
            receipt_path.write_text(json.dumps(original), encoding="utf-8")
            expected_inputs = {
                key: original[key]
                for key in ("schema", "slice", "builder_image", "musl_image", "clang_sha256", "source_receipt_sha256", "profile_sha256")
            }
            self.assertFalse(BUILD.needs_relink(binary, receipt_path, trace, expected_inputs))
            preserved = BUILD.validate_retained_provenance(
                original,
                {
                    **expected_inputs,
                    "executable_sha256": original["executable_sha256"],
                    "trace_sha256": original["trace_sha256"],
                },
            )
            self.assertEqual(preserved["producer_revision"], "1" * 40)
            self.assertEqual(preserved["duration_seconds"], 42.5)

    def test_mismatch_forces_relink_and_refuses_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            receipt_path = root / "provenance.json"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(VALID_TRACE, encoding="utf-8")
            original = valid_provenance(binary, trace, slice_name="s2")
            receipt_path.write_text(json.dumps(original), encoding="utf-8")
            base_inputs = {
                key: original[key]
                for key in ("schema", "slice", "builder_image", "musl_image", "clang_sha256", "source_receipt_sha256", "profile_sha256")
            }
            for field, changed in (
                ("builder_image", "sha256:" + "f" * 64),
                ("source_receipt_sha256", "e" * 64),
                ("musl_image", "ghcr.io/joshuarli/musl-toolchain@sha256:" + "d" * 64),
                ("clang_sha256", "d" * 64),
                ("profile_sha256", S3_PROFILE_SHA256),
                ("slice", "s3"),
            ):
                with self.subTest(field=field):
                    mutated_inputs = {**base_inputs, field: changed}
                    self.assertTrue(BUILD.needs_relink(binary, receipt_path, trace, mutated_inputs))
                    with self.assertRaisesRegex(ScriptFailure, f"mismatch for {field}"):
                        BUILD.validate_retained_provenance(
                            original,
                            {
                                **mutated_inputs,
                                "executable_sha256": original["executable_sha256"],
                                "trace_sha256": original["trace_sha256"],
                            },
                        )


if __name__ == "__main__":
    unittest.main()
