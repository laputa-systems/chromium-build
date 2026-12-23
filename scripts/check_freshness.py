#!/usr/bin/env python3
"""Check the pinned Chromium version against the newest stable releases.

Exit 0 when the pin is current or a newer stable release is still within the allowed age, 1 when a
newer stable release is older than that, and 2 when the check could not be made.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from script_support import JsonObject

ROOT = Path(__file__).resolve().parents[1]
LOCKS = {"linux": "config/inputs.lock", "mac": "config/macos.inputs.lock"}
RELEASES = "https://versionhistory.googleapis.com/v1/chrome/platforms/{platform}/channels/stable/versions/all/releases?order_by=starttime%20desc&page_size=200"


@dataclass(frozen=True)
class Release:
    version: str
    started: datetime

    @property
    def order(self) -> tuple[int, ...]:
        return version_order(self.version)


def version_order(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def pinned_version(platform: str, root: Path = ROOT) -> str:
    return json.loads((root / LOCKS[platform]).read_text(encoding="utf-8"))["chromium"]["version"]


def parse_releases(document: JsonObject) -> list[Release]:
    releases = [Release(entry["version"], datetime.fromisoformat(entry["serving"]["startTime"])) for entry in document["releases"]]
    if not releases:
        raise ValueError("the release history is empty")
    return releases


def stale_since(pin: str, releases: list[Release], now: datetime, allowed: timedelta) -> Release | None:
    """The oldest stable release newer than the pin, if it is older than the allowed age."""
    newer = [release for release in releases if release.order > version_order(pin)]
    first = min(newer, key=lambda release: release.started, default=None)
    return first if first and now - first.started > allowed else None


def fetch_releases(platform: str) -> list[Release]:
    with urllib.request.urlopen(RELEASES.format(platform=platform), timeout=30) as response:
        return parse_releases(json.load(response))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--platform", choices=sorted(LOCKS), default="linux", help="whose input lock to check (default: linux)")
    parser.add_argument("--max-age-days", type=int, default=14, help="allowed age of the oldest newer stable release (default: 14)")
    args = parser.parse_args()
    try:
        pin = pinned_version(args.platform)
        releases = fetch_releases(args.platform)
        now = datetime.now(UTC)
        stale = stale_since(pin, releases, now, timedelta(days=args.max_age_days))
        newest = max(releases, key=lambda release: release.order)
    except (OSError, ValueError, KeyError) as error:
        print(f"check-freshness: cannot check the {args.platform} pin: {error!r}", file=sys.stderr)
        return 2
    print(f"{args.platform}: pinned {pin}, newest stable {newest.version} ({newest.started:%Y-%m-%d})")
    if stale:
        print(
            f"check-freshness: the pin has been behind since {stale.version} ({stale.started:%Y-%m-%d}),"
            f" {(now - stale.started).days} days ago; the limit is {args.max_age_days}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
