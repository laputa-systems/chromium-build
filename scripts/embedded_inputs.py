#!/usr/bin/env python3
"""Compute a deterministic digest of the embedded config/ and scripts/ trees."""

from __future__ import annotations

import argparse
import hashlib
import os
import stat
from pathlib import Path

EMBEDDED_TREES = ("config", "scripts")
IGNORED_DIR_NAMES = frozenset({"__pycache__"})
IGNORED_SUFFIXES = (".pyc", ".pyo")


def tree_digest(root: Path) -> str:
    hasher = hashlib.sha256()
    for tree in EMBEDDED_TREES:
        base = root / tree
        if not base.is_dir():
            raise FileNotFoundError(f"missing embedded input directory: {base}")
        entries: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(name for name in dirnames if name not in IGNORED_DIR_NAMES)
            current = Path(dirpath)
            for name in sorted(filenames):
                if name.endswith(IGNORED_SUFFIXES):
                    continue
                entries.append(current / name)
        entries.sort(key=lambda path: path.relative_to(root).as_posix())
        for path in entries:
            rel = path.relative_to(root).as_posix()
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode):
                target = os.readlink(path)
                hasher.update(f"L\0{rel}\0{target}\0".encode())
            elif stat.S_ISREG(st.st_mode):
                executable = "1" if (st.st_mode & 0o111) else "0"
                with path.open("rb") as stream:
                    content_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
                hasher.update(f"F\0{rel}\0{executable}\0{st.st_size}\0{content_sha256}\0".encode())
            else:
                raise ValueError(f"unsupported file type in embedded inputs: {path}")
    return f"sha256:{hasher.hexdigest()}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    print(tree_digest(args.root))


if __name__ == "__main__":
    main()
