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
PRODUCER_REVISION = "a" * 40
BUILDER_IMAGE = "sha256:" + "b" * 64

VALID_RAW_TRACE = """\
/opt/static-musl/usr/lib/rcrt1.o
/opt/static-musl/usr/lib/crti.o
/opt/chromium-llvm/lib/clang/24/lib/x86_64-unknown-linux-musl/clang_rt.crtbegin.o
obj/headless/headless_shell/headless_shell.o
obj/headless/headless_shell/headless_shell_main.o
/opt/static-musl/usr/lib/libc.a(exit.lo)
/opt/chromium-llvm/lib/clang/24/lib/x86_64-unknown-linux-musl/clang_rt.crtend.o
/opt/static-musl/usr/lib/crtn.o
"""

PROBE_RAW_TRACE = """\
/opt/static-musl/usr/lib/rcrt1.o
/opt/chromium-llvm/lib/clang/24/lib/x86_64-unknown-linux-musl/clang_rt.crtbegin.o
obj/base/scoped_fd_link_smoke/scoped_fd_link_smoke.o
/opt/static-musl/usr/lib/libc.a(exit.lo)
"""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_seed_patches(root: Path) -> tuple[Path, str]:
    patches_dir = ROOT / "config/patches"
    report = root / "patches.json"
    local_patches = [
        {
            "name": name,
            "sha256": sha256_bytes((patches_dir / name).read_bytes()),
        }
        for name in static_package_helpers.STATIC_HEADLESS_REQUIRED_SEED_PATCHES
    ]
    report.write_text(json.dumps({"local_patches": local_patches}, indent=2) + "\n", encoding="utf-8")
    _, receipt_sha256 = static_package_helpers.static_headless_source_receipt(ROOT, report)
    return report, receipt_sha256


def bound_trace(raw_trace: str, binary: Path) -> str:
    return static_package_helpers.bind_static_headless_trace(
        raw_trace, "headless_shell", sha256_bytes(binary.read_bytes())
    )


def valid_provenance(
    binary: Path,
    trace: Path,
    source_receipt_sha256: str,
    *,
    slice_name: str = "s2",
    producer_revision: str = PRODUCER_REVISION,
    builder_image: str = BUILDER_IMAGE,
) -> dict[str, object]:
    return {
        "schema": 1,
        "slice": slice_name,
        "producer_revision": producer_revision,
        "builder_image": builder_image,
        "musl_image": static_package_helpers.MUSL_IMAGE,
        "clang_sha256": CLANG_SHA256,
        "source_receipt_sha256": source_receipt_sha256,
        "profile_sha256": S2_PROFILE_SHA256 if slice_name == "s2" else S3_PROFILE_SHA256,
        "executable_sha256": sha256_bytes(binary.read_bytes()),
        "trace_sha256": sha256_bytes(trace.read_bytes()),
    }


class StaticHeadlessPackagingProvenanceTest(unittest.TestCase):
    def test_accepts_complete_verified_receipt_and_bound_headless_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed_patches, source_receipt_sha256 = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(bound_trace(VALID_RAW_TRACE, binary), encoding="utf-8")
            receipt = valid_provenance(binary, trace, source_receipt_sha256, slice_name="s2")
            verified = PACKAGE.verify_static_headless_provenance(
                receipt,
                binary,
                trace,
                ROOT,
                seed_patches=seed_patches,
                expected_builder_image=BUILDER_IMAGE,
                expected_producer_revision=PRODUCER_REVISION,
            )
            self.assertEqual(verified, receipt)

    def test_refuses_mixed_evidence_probe_binary_with_real_trace_and_synthetic_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed_patches, source_receipt_sha256 = write_seed_patches(root)
            real_headless = root / "real_headless_shell"
            probe_binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            real_headless.write_bytes(b"genuine-s2-headless-shell")
            probe_binary.write_bytes(b"scoped-fd-probe-binary")
            trace.write_text(bound_trace(VALID_RAW_TRACE, real_headless), encoding="utf-8")
            synthetic_receipt = valid_provenance(
                probe_binary,
                trace,
                source_receipt_sha256,
                slice_name="s3",
            )
            with self.assertRaisesRegex(RuntimeError, "output digest does not match"):
                PACKAGE.verify_static_headless_provenance(
                    synthetic_receipt,
                    probe_binary,
                    trace,
                    ROOT,
                    seed_patches=seed_patches,
                    expected_builder_image=BUILDER_IMAGE,
                    expected_producer_revision=PRODUCER_REVISION,
                )

    def test_refuses_unbound_trace_without_link_output_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed_patches, source_receipt_sha256 = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(VALID_RAW_TRACE, encoding="utf-8")
            receipt = valid_provenance(binary, trace, source_receipt_sha256, slice_name="s2")
            with self.assertRaisesRegex(RuntimeError, "missing its recorded link output binding"):
                PACKAGE.verify_static_headless_provenance(
                    receipt,
                    binary,
                    trace,
                    ROOT,
                    seed_patches=seed_patches,
                    expected_builder_image=BUILDER_IMAGE,
                    expected_producer_revision=PRODUCER_REVISION,
                )

    def test_refuses_three_field_probe_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed_patches, _ = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"scoped-fd-probe")
            trace.write_text(bound_trace(PROBE_RAW_TRACE, binary), encoding="utf-8")
            three_field = {
                "slice": "s3",
                "executable_sha256": sha256_bytes(binary.read_bytes()),
                "trace_sha256": sha256_bytes(trace.read_bytes()),
            }
            with self.assertRaisesRegex(RuntimeError, "schema 1"):
                PACKAGE.verify_static_headless_provenance(
                    three_field,
                    binary,
                    trace,
                    ROOT,
                    seed_patches=seed_patches,
                    expected_builder_image=BUILDER_IMAGE,
                    expected_producer_revision=PRODUCER_REVISION,
                )

    def test_refuses_scoped_fd_probe_trace_even_with_complete_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed_patches, source_receipt_sha256 = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"scoped-fd-probe")
            trace.write_text(bound_trace(PROBE_RAW_TRACE, binary), encoding="utf-8")
            receipt = valid_provenance(binary, trace, source_receipt_sha256, slice_name="s2")
            with self.assertRaisesRegex(RuntimeError, "does not bind headless_shell"):
                PACKAGE.verify_static_headless_provenance(
                    receipt,
                    binary,
                    trace,
                    ROOT,
                    seed_patches=seed_patches,
                    expected_builder_image=BUILDER_IMAGE,
                    expected_producer_revision=PRODUCER_REVISION,
                )

    def test_requires_builder_image_digest_and_producer_revision_unconditionally(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed_patches, source_receipt_sha256 = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(bound_trace(VALID_RAW_TRACE, binary), encoding="utf-8")
            receipt = valid_provenance(binary, trace, source_receipt_sha256, slice_name="s2")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BUILDER_IMAGE_DIGEST", None)
                os.environ.pop("CHROMIUM_SOURCE_REVISION", None)
                with self.assertRaisesRegex(RuntimeError, "CHROMIUM_SOURCE_REVISION"):
                    PACKAGE.verify_static_headless_provenance(
                        receipt,
                        binary,
                        trace,
                        ROOT,
                        seed_patches=seed_patches,
                    )
                with self.assertRaisesRegex(RuntimeError, "BUILDER_IMAGE_DIGEST"):
                    PACKAGE.verify_static_headless_provenance(
                        receipt,
                        binary,
                        trace,
                        ROOT,
                        seed_patches=seed_patches,
                        expected_producer_revision=PRODUCER_REVISION,
                    )

    def test_refuses_missing_or_mismatched_provenance_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed_patches, source_receipt_sha256 = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(bound_trace(VALID_RAW_TRACE, binary), encoding="utf-8")
            base = valid_provenance(binary, trace, source_receipt_sha256, slice_name="s2")
            cases = [
                ("producer_revision", "0a098d6", "producer_revision"),
                ("producer_revision", "9" * 40, "does not match the expected revision"),
                ("builder_image", "not-a-digest", "builder_image"),
                ("builder_image", "sha256:" + "9" * 64, "does not match BUILDER_IMAGE_DIGEST"),
                ("musl_image", "ghcr.io/joshuarli/musl-toolchain@sha256:" + "0" * 64, "musl_image"),
                ("clang_sha256", "0" * 64, "clang_sha256"),
                ("source_receipt_sha256", None, "source_receipt_sha256"),
                ("source_receipt_sha256", "c" * 64, "does not match the recorded source inputs"),
                ("profile_sha256", S3_PROFILE_SHA256, "profile_sha256"),
            ]
            for field, bad_value, pattern in cases:
                with self.subTest(field=field, bad_value=bad_value):
                    mutated = dict(base)
                    if bad_value is None:
                        mutated.pop(field)
                    else:
                        mutated[field] = bad_value
                    with self.assertRaisesRegex(RuntimeError, pattern):
                        PACKAGE.verify_static_headless_provenance(
                            mutated,
                            binary,
                            trace,
                            ROOT,
                            seed_patches=seed_patches,
                            expected_builder_image=BUILDER_IMAGE,
                            expected_producer_revision=PRODUCER_REVISION,
                        )

    def test_refuses_missing_or_stale_seed_patches_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed_patches, source_receipt_sha256 = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(bound_trace(VALID_RAW_TRACE, binary), encoding="utf-8")
            receipt = valid_provenance(binary, trace, source_receipt_sha256, slice_name="s2")
            with self.assertRaisesRegex(RuntimeError, "missing seed patches report"):
                PACKAGE.verify_static_headless_provenance(
                    receipt,
                    binary,
                    trace,
                    ROOT,
                    seed_patches=root / "nonexistent-patches.json",
                    expected_builder_image=BUILDER_IMAGE,
                    expected_producer_revision=PRODUCER_REVISION,
                )
            seed_patches.write_text(json.dumps({"local_patches": []}) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "does not match the recorded source inputs"):
                PACKAGE.verify_static_headless_provenance(
                    receipt,
                    binary,
                    trace,
                    ROOT,
                    seed_patches=seed_patches,
                    expected_builder_image=BUILDER_IMAGE,
                    expected_producer_revision=PRODUCER_REVISION,
                )
            with self.assertRaisesRegex(ValueError, "update-integration"):
                static_package_helpers.static_headless_source_receipt(ROOT, seed_patches)

    def test_refuses_trace_with_shared_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed_patches, source_receipt_sha256 = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(bound_trace(VALID_RAW_TRACE + "/usr/lib/libexpat.so.1\n", binary), encoding="utf-8")
            receipt = valid_provenance(binary, trace, source_receipt_sha256, slice_name="s2")
            with self.assertRaisesRegex(RuntimeError, "shared library"):
                PACKAGE.verify_static_headless_provenance(
                    receipt,
                    binary,
                    trace,
                    ROOT,
                    seed_patches=seed_patches,
                    expected_builder_image=BUILDER_IMAGE,
                    expected_producer_revision=PRODUCER_REVISION,
                )


class StaticHeadlessRetainedLinkTest(unittest.TestCase):
    def test_reuse_preserves_original_producer_revision_when_identities_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, source_receipt_sha256 = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            receipt_path = root / "provenance.json"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(bound_trace(VALID_RAW_TRACE, binary), encoding="utf-8")
            original = valid_provenance(binary, trace, source_receipt_sha256, slice_name="s2")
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

    def test_unbound_or_mismatched_trace_forces_relink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, source_receipt_sha256 = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            receipt_path = root / "provenance.json"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(VALID_RAW_TRACE, encoding="utf-8")
            original = valid_provenance(binary, trace, source_receipt_sha256, slice_name="s2")
            receipt_path.write_text(json.dumps(original), encoding="utf-8")
            expected_inputs = {
                key: original[key]
                for key in ("schema", "slice", "builder_image", "musl_image", "clang_sha256", "source_receipt_sha256", "profile_sha256")
            }
            self.assertTrue(BUILD.needs_relink(binary, receipt_path, trace, expected_inputs))

    def test_mismatch_forces_relink_and_refuses_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, source_receipt_sha256 = write_seed_patches(root)
            binary = root / "headless_shell"
            trace = root / "headless_shell.link"
            receipt_path = root / "provenance.json"
            binary.write_bytes(b"fake-headless-shell")
            trace.write_text(bound_trace(VALID_RAW_TRACE, binary), encoding="utf-8")
            original = valid_provenance(binary, trace, source_receipt_sha256, slice_name="s2")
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
