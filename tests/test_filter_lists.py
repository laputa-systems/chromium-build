import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import filter_lists
from script_support import JsonObject, ScriptFailure

ROOT = Path(__file__).resolve().parents[1]
POLICY: JsonObject = {
    "allowed_licenses": ["GPL-3.0-only", "MIT"],
    "excluded": {"nc": "non-commercial terms"},
    "lists": {
        "good": {"license": "GPL-3.0-only OR MIT", "texts": ["GPL-3.0.txt"], "states": "example.org/LICENSE"},
        "quiet": {"license": "MIT", "texts": ["MIT.txt"], "evidence": "https://example.org/LICENSE"},
    },
}


def write_filters(root: Path, names: tuple[str, ...]) -> Path:
    lists = root / "assets/filters"
    lists.mkdir(parents=True)
    catalog = {"assets.json": {"content": "internal", "contentURL": ["assets/assets.json"]}}
    for name in names:
        (lists / f"{name}.txt").write_text("! Licence: https://example.org/LICENSE\n||ads.example^\n", encoding="utf-8")
        catalog[name] = {"content": "filters", "title": f"{name} \u2013 list", "contentURL": [f"assets/filters/{name}.txt", f"https://example.org/{name}.txt"]}
    (root / "assets/assets.json").write_text(json.dumps(catalog), encoding="utf-8")
    files = {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(root.rglob("*")) if path.is_file()}
    (root / "manifest.json").write_text(json.dumps({"failed": [], "files": files}), encoding="utf-8")
    return root


class FilterListTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.policy = copy.deepcopy(POLICY)

    def test_an_excluded_list_leaves_the_files_the_catalog_and_the_manifest(self) -> None:
        filters = write_filters(self.root, ("good", "nc", "quiet"))
        with self.assertRaisesRegex(ScriptFailure, "excluded filter lists \\['nc'\\] are still in the catalog"):
            filter_lists.check(filters, self.policy)
        self.assertEqual(sorted(filter_lists.prune(filters, self.policy)), ["good", "quiet"])
        catalog = json.loads((filters / "assets/assets.json").read_text(encoding="utf-8"))
        manifest = json.loads((filters / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(catalog), ["assets.json", "good", "quiet"])
        self.assertNotIn("assets/filters/nc.txt", manifest["files"])
        self.assertFalse((filters / "assets/filters/nc.txt").exists())
        before = (filters / "manifest.json").read_bytes()
        filter_lists.prune(filters, self.policy)
        self.assertEqual((filters / "manifest.json").read_bytes(), before)

    def test_a_new_list_without_a_recorded_licence_stops_the_build(self) -> None:
        filters = write_filters(self.root, ("good", "new", "quiet"))
        with self.assertRaisesRegex(ScriptFailure, "\\['new'\\] have no licence"):
            filter_lists.prune(filters, self.policy)

    def test_a_licence_outside_the_allowlist_stops_the_build(self) -> None:
        filters = write_filters(self.root, ("good", "quiet"))
        self.policy["lists"]["good"]["license"] = "GPL-3.0-only AND CC-BY-NC-SA-4.0"
        with self.assertRaisesRegex(ScriptFailure, "good: licence \\['CC-BY-NC-SA-4.0'\\] is not allowed"):
            filter_lists.prune(filters, self.policy)

    def test_a_header_that_stops_stating_the_licence_stops_the_build(self) -> None:
        filters = write_filters(self.root, ("good", "quiet"))
        self.policy["lists"]["good"]["states"] = "example.org/OLD"
        with self.assertRaisesRegex(ScriptFailure, "good no longer states"):
            filter_lists.prune(filters, self.policy)

    def test_a_list_file_the_catalog_does_not_name_stops_the_build(self) -> None:
        filters = write_filters(self.root, ("good", "quiet"))
        (filters / "assets/filters/stray.txt").write_text("||x^\n", encoding="utf-8")
        with self.assertRaisesRegex(ScriptFailure, "stray"):
            filter_lists.prune(filters, self.policy)

    def test_the_repository_policy_allows_no_unknown_or_non_commercial_licence(self) -> None:
        policy = json.loads((ROOT / "config/filter-lists.json").read_text(encoding="utf-8"))
        origins = json.loads((ROOT / "config/licenses/sources.json").read_text(encoding="utf-8"))
        filter_lists.check_policy(policy)
        self.assertLessEqual({"BGR-0", "plowe-0", "dpollock-0", "POL-0"}, set(policy["excluded"]))
        self.assertFalse([name for name in policy["allowed_licenses"] if "-NC" in name or name == "NOASSERTION"])
        for name, entry in policy["lists"].items():
            for text in entry["texts"]:
                with self.subTest(list=name, text=text):
                    self.assertEqual(hashlib.sha256((ROOT / "config/licenses" / text).read_bytes()).hexdigest(), origins[text]["sha256"])


if __name__ == "__main__":
    unittest.main()
