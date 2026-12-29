from __future__ import annotations

import argparse
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import desktop_checks
import desktop_test_fast
import linux_product
from script_support import ScriptFailure
from test_desktop_runtime import write_stage_inputs

ROOT = Path(__file__).resolve().parents[1]
STAGE = runpy.run_path(str(ROOT / "scripts/stage-runtime.py"))
PACKAGE = runpy.run_path(str(ROOT / "scripts/package-runtime.py"))
DRIVER = runpy.run_path(str(ROOT / "scripts/test-fast-driver.py"))
FUNCTIONAL = runpy.run_path(str(ROOT / "scripts/test-functional-driver.py"))
PREPARE = runpy.run_path(str(ROOT / "scripts/prepare-source-driver.py"))


class DesktopProductTests(unittest.TestCase):
    def test_native_gn_for_chromium_credits(self):
        link_tools = runpy.run_path(str(ROOT / "scripts/prepare-source.py"))["add_builder_links"]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            gn = source / "buildtools/linux64/gn"
            gn.parent.mkdir(parents=True)
            gn.write_bytes(b"amd64")
            link_tools(source)
            self.assertEqual(gn.read_bytes(), b"amd64")
            link_tools(source, arm64=True)
            self.assertEqual(gn.readlink(), Path("/usr/bin/gn"))

    def test_chromium_desktop_collection(self):
        with tempfile.TemporaryDirectory() as directory:
            out, source, deps = write_stage_inputs(Path(directory))
            deps.write_text("chrome\nlocales/en-US.pak\nlocales/de.pak\n")
            desktop = linux_product.desktop("chromium", "chromium-wayland-release")
            files, generated, _ = STAGE["collect_desktop_files"](out / "chrome", deps, source, desktop)
            names = {str(path) for path in files}
            self.assertTrue({"chrome", "chrome_crashpad_handler", "chrome_sandbox", "chromium.png", "locales/en-US.pak"} <= names)
            self.assertNotIn("locales/de.pak", names)
            self.assertIn("Exec=chromium %U", generated[Path("chromium.desktop")])

    def test_stage_dispatches_desktop(self):
        main = STAGE["main"]
        with patch.dict(os.environ, {"CHROMIUM_PROFILE": "chromium-wayland-release"}), patch("sys.argv", ["stage-runtime", "--chrome", "/out/chrome", "--output", "/stage"]), patch.dict(main.__globals__, {"stage_desktop": Mock(), "stage_chromium": Mock(), "find_source_root": Mock(return_value=Path("/src"))}):
            main()
            self.assertEqual(main.__globals__["stage_desktop"].call_args.args[-1].executable, "chrome")
            main.__globals__["stage_chromium"].assert_not_called()

    def test_package_desktop_launcher_executes_chrome(self):
        main = PACKAGE["main"]
        with patch.dict(os.environ, {"CHROMIUM_PROFILE": "chromium-wayland-release"}), patch("sys.argv", ["package-runtime", "--stage", "/stage", "--output", "/package"]), patch.dict(main.__globals__, {"package_desktop": Mock(), "package_chromium": Mock()}):
            main()
            self.assertEqual(main.__globals__["package_desktop"].call_args.args[-1].executable, "chrome")
            main.__globals__["package_chromium"].assert_not_called()
        self.assertIn('exec "$root/chrome" "$@"', PACKAGE["LAUNCHER"])

    def test_workstation_does_not_share_the_appliance_tree_or_archive(self):
        appliance = linux_product.resolve("chromium", "amd64", "chromium-wayland-release", ROOT)
        workstation = linux_product.resolve("chromium", "amd64", "chromium-desktop-release", ROOT)
        self.assertEqual(workstation.inputs_lock, appliance.inputs_lock)
        self.assertEqual(workstation.package_lock, appliance.package_lock)
        self.assertNotEqual(workstation.work_volume, appliance.work_volume)
        self.assertNotEqual(workstation.image, appliance.image)
        arm = linux_product.resolve("chromium", "aarch64", "chromium-desktop-release", ROOT)
        self.assertEqual(arm.arch, "arm64")
        self.assertIn("alsa-lib-dev=1.2.15.3-r0", linux_product.package_world(arm.package_lock))
        for other in (workstation, linux_product.resolve("chromium", "arm64", "chromium-wayland-release", ROOT)):
            self.assertNotEqual(arm.work_volume, other.work_volume)
            self.assertNotEqual(arm.image, other.image)
        with self.assertRaisesRegex(ScriptFailure, "amd64 only"):
            linux_product.resolve("chromium", "arm64", "headless-release", ROOT)

    def test_workstation_changes_only_its_own_patches(self):
        appliance = PREPARE["desktop_patches"]("chromium-wayland-release")
        workstation = PREPARE["desktop_patches"]("chromium-desktop-release")
        self.assertEqual([name for name in appliance if name not in workstation], ["desktop-no-devtools-frontend.patch"])
        self.assertEqual(
            [name for name in workstation if name not in appliance],
            ["desktop-views-omnibox-popup.patch", "adblock-prebuilt-engine.patch", "desktop-arm64-helper-sysroot.patch"],
        )
        for name in workstation:
            self.assertTrue((ROOT / "config/patches" / name).is_file(), name)

    def test_loose_devtools_inputs_are_not_staged(self):
        loose = "gen/third_party/devtools-frontend/src/front_end/Tests.js"
        with tempfile.TemporaryDirectory() as directory:
            out, source, deps = write_stage_inputs(Path(directory))
            (out / loose).parent.mkdir(parents=True)
            (out / loose).write_text("export {};\n", encoding="utf-8")
            deps.write_text(f"chrome\nlocales/en-US.pak\n{loose}\n", encoding="utf-8")
            desktop = linux_product.desktop("chromium", "chromium-desktop-release")
            with self.assertRaises(FileNotFoundError):
                STAGE["collect_desktop_files"](out / "chrome", deps, source, desktop)
            for name in linux_product.PREBUILT_ADBLOCK_ENGINE:
                (out / name).parent.mkdir(parents=True, exist_ok=True)
                (out / name).write_bytes(b"engine")
            files, _, omitted = STAGE["collect_desktop_files"](out / "chrome", deps, source, desktop)
        self.assertLessEqual(set(linux_product.PREBUILT_ADBLOCK_ENGINE), {str(path) for path in files})
        self.assertNotIn(loose, {str(path) for path in files})
        self.assertIn({"path": "gen/third_party/devtools-frontend", "reason": "packed in resources.pak"}, omitted)

    def test_symbols_are_archived_beside_the_package(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            symbols = root / "stage-symbols"
            symbols.mkdir()
            (symbols / "chrome.debug").write_bytes(b"symbols")
            entry = {"path": "chrome.debug", "size": 7, "sha256": PACKAGE["digest"](symbols / "chrome.debug")}
            manifest = {"symbols": [entry]}
            record = PACKAGE["package_symbols"](root / "stage", manifest, "chromium-desktop-1-r2", root / "artifacts")
            archive = root / "artifacts/chromium-desktop-1-r2.symbols.tar.xz"
            self.assertEqual(record["archive"], archive.name)
            self.assertEqual(record["sha256"], PACKAGE["digest"](archive))
            (symbols / "chrome.debug").write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "symbols are missing or changed"):
                PACKAGE["package_symbols"](root / "stage", manifest, "chromium-desktop-1-r2", root / "artifacts")

    def test_workstation_leaves_mesa_to_the_system(self):
        self.assertFalse(set(STAGE["MESA_SEEDS"]) & set(STAGE["system_seeds"]("amd64", bundle_mesa=False)))
        self.assertIn("GBM_BACKENDS_PATH", PACKAGE["LAUNCHER"])
        self.assertNotIn("GBM_BACKENDS_PATH", PACKAGE["SYSTEM_MESA_LAUNCHER"])

    def test_net_log_naming_a_helium_host_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "net-log.json"
            clean = '{"constants":{},"events":[{"params":{"url":"http://127.0.0.1:1/"}}]}'
            log.write_text(clean, encoding="utf-8")
            self.assertEqual(desktop_checks.check_net_log(log)["url_hosts"], {"127.0.0.1": 1})
            for content in (clean.replace("127.0.0.1:1", "services.helium.imput.net"), "{}"):
                log.write_text(content, encoding="utf-8")
                with self.assertRaises(desktop_checks.DesktopCheckError):
                    desktop_checks.check_net_log(log)

    def test_driver_dispatch(self):
        for module in (DRIVER, FUNCTIONAL):
            for product, profile, script in (("chromium", "chromium-wayland-release", "desktop_test_fast.py"), ("chromium", "chromium-desktop-release", "desktop_test_fast.py"), ("chromium", "headless-release", "test-fast.py" if module is DRIVER else "test-functional.py")):
                if module is FUNCTIONAL and profile == "headless-release":
                    continue
                with self.subTest(product=product, profile=profile, driver=module["__file__"]), tempfile.TemporaryDirectory() as directory:
                    work = Path(directory)
                    (work / "metadata").mkdir()
                    (work / "metadata" / f"build-{profile}.json").write_text("{}")
                    calls = []
                    def fake_run(command, *, calls=calls, **kwargs):
                        calls.append(command)
                        return SimpleNamespace(stdout="/out/chrome\n")
                    env = {"CHROMIUM_BUILD_ROOT": str(ROOT), "CHROMIUM_WORK_ROOT": str(work), "CHROMIUM_PRODUCT": product, "CHROMIUM_PROFILE": profile, "NETWORK_MODE": "none"}
                    with patch.dict(os.environ, env, clear=True), patch.dict(module["main"].__globals__, {"run": fake_run}), patch("os.geteuid", return_value=1000):
                        module["main"]()
                    command = calls[-1]
                    self.assertEqual(Path(command[1]).name, script)
                    if product == "chromium" and profile == "chromium-wayland-release":
                        self.assertIn("--product", command)
                        self.assertIn(str(ROOT / "config/inputs.lock"), command)

    def test_harness_runs_headless_before_owned_sway(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            args = argparse.Namespace(output=output, inputs_lock=ROOT / "config/inputs.lock", product="chromium", profile="chromium-wayland-release", browser=output / "chrome", headless_only=False)
            headless = Mock(return_value={"passed": True})
            sway = Mock()
            sway.prepare.side_effect = RuntimeError("sway started")
            sway.log_path = output / "sway.log"
            with patch.object(desktop_test_fast, "run_headless", headless), patch.object(desktop_test_fast, "HeadlessSway", return_value=sway) as constructor, patch.object(desktop_test_fast.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="Chromium 156.0.8078.79", stderr="")), self.assertRaisesRegex(RuntimeError, "sway started"):
                desktop_test_fast.run(args)
            self.assertEqual(headless.call_args.args[-1], "Chrome/156.0.8078.79")
            constructor.assert_called_once()
            sway.prepare.assert_called_once()
            sway.stop.assert_called_once()

    def test_desktop_identity_and_fixture(self):
        chromium = linux_product.desktop("chromium", "chromium-wayland-release")
        assert chromium is not None
        lock = json.loads((ROOT / chromium.inputs).read_text())
        self.assertEqual(f"{chromium.browser_prefix}/{lock['chromium']['version']}", "Chrome/156.0.8078.79")
        self.assertTrue((ROOT / "tests/fixtures" / chromium.fixture).is_file())


if __name__ == "__main__":
    unittest.main()
