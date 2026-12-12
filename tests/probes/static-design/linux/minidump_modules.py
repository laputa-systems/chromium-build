import struct
import sys
from collections.abc import Iterator
from pathlib import Path


def modules(data: bytes) -> Iterator[tuple[str, str | None]]:
    magic, _, stream_count, directory = struct.unpack_from("<4sIII", data)
    if magic != b"MDMP":
        raise ValueError("expected a minidump")
    for index in range(stream_count):
        stream_type, _, offset = struct.unpack_from("<III", data, directory + 12 * index)
        if stream_type != 4:
            continue
        count, = struct.unpack_from("<I", data, offset)
        for module_index in range(count):
            entry = offset + 4 + 108 * module_index
            name_offset, = struct.unpack_from("<I", data, entry + 20)
            length, = struct.unpack_from("<I", data, name_offset)
            name = data[name_offset + 4:name_offset + 4 + length].decode("utf-16-le")
            cv_size, cv_offset = struct.unpack_from("<II", data, entry + 76)
            record = data[cv_offset:cv_offset + cv_size]
            build_id = record[4:].hex() if record[:4] == b"LEpB" else None
            yield name, build_id
        return


if __name__ == "__main__":
    for dump in sys.argv[1:]:
        entries = list(modules(Path(dump).read_bytes()))
        print(f"{dump}: modules={len(entries)}")
        for name, build_id in entries:
            print(f"  {name} build-id={build_id}")
