import hashlib
import io
import json
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import release_notices
from linux_product import Product, resolve
from script_support import JsonObject, ScriptFailure
from test_filter_lists import POLICY, write_filters

COMMIT = "0123456789abcdef0123456789abcdef01234567"
PROFILE = "chromium-desktop-release"


def add(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mtime = len(data), 1_700_000_000
    archive.addfile(info, io.BytesIO(data))


def pin(path: Path) -> JsonObject:
    data = path.read_bytes()
    return {"filename": path.name, "url": f"https://example.org/{path.name}", "size": len(data),
            "sha512": hashlib.sha512(data).hexdigest(), "sha256": hashlib.sha256(data).hexdigest(), "version": "1"}


class ReleaseNoticesTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.root, self.work, self.package = self.base / "root", self.base / "work", self.base / "out/package"
        texts = {"lib.txt": b"library terms\n", "GPL-3.0.txt": b"gpl terms\n", "MIT.txt": b"mit terms\n", "seahash.txt": b"seahash terms\n"}
        for name, data in texts.items():
            self.put(self.root / "config/licenses" / name, data)
        self.put_json(self.root / "config/licenses/sources.json", {name: {"sha256": hashlib.sha256(data).hexdigest(), "from": "test"} for name, data in texts.items()})
        self.put_json(self.root / "config/filter-lists.json", {**POLICY, "excluded": {}})
        self.put(self.root / "config/patches/adblock-a.patch", b"adblock\n")
        self.put(self.root / "scripts/build.py", b"pass\n")

        self.put(self.work / "src/LICENSE", b"chromium terms\n")
        filters = write_filters(self.work / "src/third_party/adblock_filters", ("good", "quiet"))
        self.put(self.work / "metadata/patches/local/adblock-a.patch", b"adblock\n")
        self.put_json(self.work / "metadata/patches.json", {"entries": [], "source_layers": {}, "local_patches": [
            {"name": "adblock-a.patch", "sha256": hashlib.sha256(b"adblock\n").hexdigest()}]})
        self.put(self.work / f"metadata/{PROFILE}.args.gn", b"is_musl = true\n")
        inputs = self.work / "inputs"
        self.put(inputs / "lib-1.tar.gz", b"library source")
        self.put(inputs / "ungoogled.tar.gz", b"ungoogled source")
        with tarfile.open(inputs / "seahash-4.1.0.crate", "w:gz") as archive:
            add(archive, "seahash-4.1.0/Cargo.toml", b'[package]\nname = "seahash"\nlicense = "MIT/Apache-2.0"\n')
        self.put_json(self.work / "metadata/adblock.json", {"crates": [{"name": "seahash", "version": "4.1.0", "sha256": pin(inputs / "seahash-4.1.0.crate")["sha256"]}]})
        base = {"archive_url": "https://example.org/base.tar", "archive_sha512": "a" * 128}
        self.put_json(self.root / "config/inputs.lock", {
            "chromium": base,
            "toolchain": {"architectures": {"amd64": {"linux_arch": "x86_64"}, "arm64": {"linux_arch": "aarch64"}}},
            "source_inputs": {"ungoogled": pin(inputs / "ungoogled.tar.gz"), "linux_overlay": {"url": "https://example.org/overlay.tar", "sha512": "b" * 128}},
            "adblock_inputs": {"adblock_filters": {"filename": "filters.tar.gz", "url": "https://example.org/filters.tar.gz", "sha256": "d" * 64, "sha512": "c" * 128},
                               "crate-seahash": pin(inputs / "seahash-4.1.0.crate")},
        })
        self.put_json(self.root / "config/packages.lock", {"resolved": ["lib-1.0-r1"]})
        self.notices: JsonObject = {
            "source_inputs": {"lib-1.tar.gz": pin(inputs / "lib-1.tar.gz")},
            "crate_texts": {"seahash": ["seahash.txt"]},
            "components": [
                {"name": "chromium", "version": "1", "license": "BSD-3-Clause", "declared_by": "LICENSE", "files": ["chrome", "*.pak"], "texts": ["source:LICENSE"], "inputs": ["chromium"]},
                {"name": "adblock", "version": "1", "license": "GPL-3.0-only", "declared_by": "LICENSE", "files": ["chrome", "resources/*"], "texts": ["GPL-3.0.txt"],
                 "source": "https://example.org/adblock", "source_by": "The patches are the source.", "patches": ["local/adblock-*"]},
                {"name": "lib", "packages": ["lib-1.0-r1"], "license": "LGPL-2.1-or-later AND LicenseRef-odd", "declared_by": "Alpine", "files": ["lib/lib.so.1"], "texts": ["lib.txt"],
                 "source": "https://example.org/lib-1.tar.gz", "source_inputs": ["lib-1.tar.gz"]},
            ],
        }
        for name in ("chrome", "resources.pak", "lib/lib.so.1", "resources/helium_adblock/engine/engine.bin"):
            self.put(self.package / name, name.encode())
        self.put(self.package / release_notices.STAGED_CATALOG, (filters / "assets/assets.json").read_bytes())

    def put(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def put_json(self, path: Path, value: object) -> None:
        self.put(path, json.dumps(value).encode())

    def add_notices(self, arch: str = "amd64") -> JsonObject:
        self.put_json(self.root / "config/notices.json", self.notices)
        tree = self.base / "tree.tar"
        if not tree.exists():
            with tarfile.open(tree, "w", format=tarfile.PAX_FORMAT, pax_headers={"comment": COMMIT}) as archive:
                for path in sorted(self.root.rglob("*")):
                    if path.is_file():
                        add(archive, f"chromium-build/{path.relative_to(self.root)}", path.read_bytes())
        lock = self.root / "config/inputs.lock"
        product = Product("chromium", arch, PROFILE, "1", "", "", "", lock, self.root / "config/packages.lock", lock, lock, lock, "chrome", "")

        def archive_source(directory: Path, name: str) -> Path:
            shutil.copytree(directory, self.base / "source")
            archive = self.base / f"{name}.tar.xz"
            archive.write_bytes(b"source archive")
            return archive

        with patch.object(release_notices, "chromium_credits", return_value={"credits.html": b"credits\n"}):
            return release_notices.add_notices(
                self.package, "chromium-desktop-1-r3", self.root / "config/notices.json",
                release_notices.Inputs(self.root, self.work, tree, product), archive_source)

    def test_the_package_carries_texts_a_source_statement_and_an_sbom(self) -> None:
        record = self.add_notices()
        self.assertEqual(record["commit"], COMMIT)
        self.assertEqual(record["sha256"], hashlib.sha256(b"source archive").hexdigest())
        licenses = {path.relative_to(self.package / "licenses").as_posix() for path in (self.package / "licenses").rglob("*") if path.is_file()}
        self.assertEqual(licenses, {"chromium/LICENSE", "chromium/credits.html", "adblock/GPL-3.0.txt", "lib/lib.txt",
                                    "rust-crates/seahash-4.1.0/seahash.txt", "filter-lists/GPL-3.0.txt", "filter-lists/MIT.txt"})
        self.assertEqual((self.package / "licenses/lib/lib.txt").read_bytes(), b"library terms\n")
        statement = (self.package / release_notices.STATEMENT).read_text(encoding="utf-8")
        for expected in (COMMIT, "https://example.org/base.tar sha512:" + "a" * 128, "https://example.org/lib-1.tar.gz sha512:", "chromium-desktop-1-r3.source.tar.xz",
                         "lib/lib.so.1 is a separate shared object", hashlib.sha256(b"adblock\n").hexdigest() + "  adblock-a.patch"):
            self.assertIn(expected, statement)
        notices = (self.package / release_notices.NOTICES).read_text(encoding="utf-8")
        self.assertIn("seahash 4.1.0\n  Licence: MIT OR Apache-2.0", notices)
        self.assertIn("Licence: MIT (stated by https://example.org/LICENSE)", notices)
        for name in ("chromium-build/config/patches/adblock-a.patch", "inputs/lib-1.tar.gz", "inputs/seahash-4.1.0.crate",
                     "patches/local/adblock-a.patch", "adblock_filters/assets/filters/good.txt", "licenses/adblock/GPL-3.0.txt", release_notices.STATEMENT):
            self.assertTrue((self.base / "source" / name).is_file(), name)

        document = json.loads((self.package / release_notices.SBOM_NAME).read_text(encoding="utf-8"))
        listed = {entry["fileName"]: entry["checksums"][1]["checksumValue"] for entry in document["files"]}
        on_disk = {f"./chromium-desktop-1-r3/{path.relative_to(self.package).as_posix()}": hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in self.package.rglob("*") if path.is_file() and path.name != release_notices.SBOM_NAME}
        self.assertEqual(listed, on_disk)
        ids = [document["SPDXID"], *(entry["SPDXID"] for key in ("packages", "files") for entry in document[key])]
        self.assertEqual(len(ids), len(set(ids)))
        for relation in document["relationships"]:
            self.assertLessEqual({relation["spdxElementId"], relation["relatedSpdxElement"]}, set(ids))
        self.assertEqual(document["hasExtractedLicensingInfos"], [{"licenseId": "LicenseRef-odd", "extractedText": "library terms\n"}])

    def refuse(self, message: str) -> None:
        with self.assertRaisesRegex(ScriptFailure, message):
            self.add_notices()
        self.assertFalse((self.base / "source").exists())

    def test_arm64_sbom_identifies_the_target_apks(self) -> None:
        self.add_notices("arm64")
        document = json.loads((self.package / release_notices.SBOM_NAME).read_text())
        urls = [ref["referenceLocator"] for pkg in document["packages"] for ref in pkg.get("externalRefs", [])]
        self.assertIn("pkg:apk/alpine/lib@1.0-r1?arch=aarch64", urls)

    def test_workstation_runtime_sources_match_headers_and_archive(self) -> None:
        root = Path(__file__).resolve().parents[1]
        notices = release_notices.read_json(root / "config/workstation-notices.json")
        for arch in ("arm64", "amd64"):
            product = resolve("chromium", arch, PROFILE, root)
            inputs = release_notices.Inputs(root, self.work, self.base / "tree.tar", product)
            lock = release_notices.read_json(product.inputs_lock)
            with patch.object(release_notices, "gather_texts", return_value={}):
                components = {c.name: c for c in release_notices.bundle_components(notices, inputs, lock, {})}
            if arch == "arm64":
                self.assertEqual(components["minigbm"].files, ["lib/libminigbm.so"])
                self.assertNotIn("gcc", components)
                self.assertEqual(components["alsa-lib"].purl, "")
                self.assertEqual(components["sqlite"].version, lock["runtime_sources"][arch]["sqlite"]["version"])
                self.assertIn("sqlite-autoconf", components["sqlite"].source[0])
                lock["runtime_sources"][arch]["nspr"]["sha512"] = "0" * 128
                with patch.object(release_notices, "gather_texts", return_value={}):
                    with self.assertRaisesRegex(ScriptFailure, "nspr: missing runtime source"):
                        release_notices.bundle_components(notices, inputs, lock, {})
            else:
                self.assertNotIn("minigbm", components)
                self.assertIn("gcc", components)
                self.assertIn("pkg:apk/alpine/", components["alsa-lib"].purl)

    def test_a_missing_text_stops_packaging(self) -> None:
        (self.root / "config/licenses/lib.txt").unlink()
        self.refuse("missing licence text .*lib.txt")

    def test_a_missing_source_tree_text_stops_packaging(self) -> None:
        (self.work / "src/LICENSE").unlink()
        self.refuse("missing licence text .*src/LICENSE")

    def test_a_component_without_texts_stops_packaging(self) -> None:
        self.notices["components"][2]["texts"] = []
        self.refuse("lib has no licence text")

    def test_an_edited_text_stops_packaging(self) -> None:
        (self.root / "config/licenses/lib.txt").write_bytes(b"other terms\n")
        self.refuse("lib.txt does not match")

    def test_a_crate_without_a_text_stops_packaging(self) -> None:
        self.notices["crate_texts"] = {}
        self.refuse("crate seahash has no licence text")

    def test_an_unclaimed_file_stops_packaging(self) -> None:
        self.put(self.package / "lib/other.so.1", b"other")
        self.refuse("claims \\['lib/other.so.1'\\]")

    def test_a_package_version_the_lock_does_not_hold_stops_packaging(self) -> None:
        self.notices["components"][2]["packages"] = ["lib-0.9-r1"]
        self.refuse("lib-0.9-r1.* is not in packages.lock")

    def test_a_copyleft_component_without_source_stops_packaging(self) -> None:
        del self.notices["components"][2]["source_inputs"]
        self.refuse("lib is under .* names no source")

    def test_a_missing_source_input_stops_packaging(self) -> None:
        (self.work / "inputs/lib-1.tar.gz").unlink()
        self.refuse("source input .*lib-1.tar.gz is missing")

    def test_a_patch_that_differs_from_its_record_stops_packaging(self) -> None:
        (self.work / "metadata/patches/local/adblock-a.patch").write_bytes(b"changed\n")
        self.refuse("adblock-a.patch differs")

    def test_a_patch_no_component_claims_stops_packaging(self) -> None:
        self.notices["components"][1]["patches"] = []
        self.refuse("claims patches \\['local/adblock-a.patch'\\]")

    def test_a_stale_packaged_catalog_stops_packaging(self) -> None:
        self.put(self.package / release_notices.STAGED_CATALOG, b"{}")
        self.refuse("packaged filter catalog is not the one")

    def test_a_list_without_a_recorded_licence_stops_packaging(self) -> None:
        filters = self.work / "src/third_party/adblock_filters"
        shutil.rmtree(filters)
        write_filters(filters, ("good", "new", "quiet"))
        self.refuse("\\['new'\\] have no licence")

    def test_a_builder_image_from_another_commit_stops_packaging(self) -> None:
        self.add_notices()
        shutil.rmtree(self.base / "source")
        self.put(self.root / "scripts/build.py", b"changed\n")
        self.refuse("does not match commit")


if __name__ == "__main__":
    unittest.main()
