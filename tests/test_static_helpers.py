"""Static helper link evidence: trace capture and the shared musl image pin."""

import importlib.util
import re
import unittest
from pathlib import Path

import static_package_helpers
from script_support import ScriptFailure

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_static_helpers", ROOT / "scripts/build-static-helpers.py")
assert SPEC is not None and SPEC.loader is not None
BUILD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILD)


class LinkTraceTest(unittest.TestCase):
    def test_trace_is_the_output_of_the_helper_link_edge_only(self):
        status = BUILD.EDGE_STATUS
        output = "\n".join([
            "ninja: Entering directory `/work/out/chromium-wayland-release'",
            f"{status}CC obj/sandbox/linux/chrome_sandbox/sandbox.o",
            "../../src/sandbox/linux/suid/sandbox.c:1:1: warning: unrelated",
            f"{status}LINK ./chrome_sandbox",
            "/opt/static-musl/usr/lib/rcrt1.o",
            "/opt/static-musl/usr/lib/libc.a(exit.lo)",
            f"{status}STAMP obj/sandbox/linux/sandbox.stamp",
            "",
        ])

        trace = BUILD.link_trace(output, "chrome_sandbox")

        self.assertEqual(trace, "/opt/static-musl/usr/lib/rcrt1.o\n/opt/static-musl/usr/lib/libc.a(exit.lo)\n")
        with self.assertRaisesRegex(ScriptFailure, "found 0"):
            BUILD.link_trace(output, "chrome_crashpad_handler")
        with self.assertRaisesRegex(ScriptFailure, "found 1"):
            BUILD.link_trace(f"{status}LINK ./chrome_sandbox\n", "chrome_sandbox")


class MuslImagePinTest(unittest.TestCase):
    def test_builder_image_and_helper_verification_pin_the_same_musl_image(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        pins = re.findall(r"^ARG STATIC_MUSL_IMAGE=(\S+)$", dockerfile, re.MULTILINE)
        self.assertEqual(pins, [static_package_helpers.MUSL_IMAGE])


if __name__ == "__main__":
    unittest.main()
