"""When a pinned Chromium version counts as out of date."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import check_freshness

NOW = datetime(2026, 12, 23, tzinfo=UTC)
FORTNIGHT = timedelta(days=14)


def history(*entries: tuple[str, int]) -> list[check_freshness.Release]:
    return check_freshness.parse_releases(
        {"releases": [{"version": version, "serving": {"startTime": (NOW - timedelta(days=days)).isoformat()}} for version, days in entries]}
    )


class FreshnessTests(unittest.TestCase):
    def test_age_counts_from_the_first_release_the_pin_misses(self):
        releases = history(("160.0.1.20", 1), ("160.0.1.9", 15), ("159.0.9.9", 40))
        stale = check_freshness.stale_since("159.0.9.9", releases, NOW, FORTNIGHT)
        self.assertEqual(stale and stale.version, "160.0.1.9")
        self.assertIsNone(check_freshness.stale_since("160.0.1.9", releases, NOW, FORTNIGHT))
        self.assertIsNone(check_freshness.stale_since("160.0.1.20", releases, NOW, FORTNIGHT))

    def test_exactly_the_allowed_age_still_passes(self):
        self.assertIsNone(check_freshness.stale_since("159.0.1.1", history(("160.0.1.1", 14)), NOW, FORTNIGHT))

    def run_main(self, opened) -> int:
        with patch("sys.argv", ["check_freshness.py"]), patch("urllib.request.urlopen", **opened), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return check_freshness.main()

    def test_exit_codes_separate_stale_from_unchecked(self):
        def answer(document):
            return {"return_value": io.StringIO(json.dumps(document))}

        old = {"version": "999.0.0.1", "serving": {"startTime": "2020-01-01T00:00:00Z"}}
        current = {"version": check_freshness.pinned_version("linux"), "serving": {"startTime": "2020-01-01T00:00:00Z"}}
        self.assertEqual(self.run_main(answer({"releases": [current]})), 0)
        self.assertEqual(self.run_main(answer({"releases": [old, current]})), 1)
        self.assertEqual(self.run_main(answer({"releases": []})), 2)
        self.assertEqual(self.run_main(answer({})), 2)
        self.assertEqual(self.run_main({"side_effect": OSError("offline")}), 2)


if __name__ == "__main__":
    unittest.main()
