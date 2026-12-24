"""Read-only reader for Chromium local storage (LevelDB), used to look at Stremio's own state.

Stremio keeps the stream that it plays for each video in local storage. The files are only read, never locked or
written, so Stremio does not notice. No third-party package is needed.
"""
from __future__ import annotations

import struct
from pathlib import Path

ORIGINS = ("https://web.stremio.com", "https://app.strem.io", "https://staging.strem.io")
_MAGIC = 0xDB4775248B80FB57


def _varint(b: bytes, p: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        c = b[p]
        p += 1
        result |= (c & 0x7F) << shift
        if c < 0x80:
            return result, p
        shift += 7


def snappy_decompress(b: bytes) -> bytes:
    size, p = _varint(b, 0)
    out = bytearray()
    n = len(b)
    while p < n:
        tag = b[p]
        p += 1
        kind = tag & 3
        if kind == 0:
            ln = tag >> 2
            if ln >= 60:
                extra = ln - 59
                ln = int.from_bytes(b[p:p + extra], "little")
                p += extra
            ln += 1
            out += b[p:p + ln]
            p += ln
            continue
        if kind == 1:
            ln = ((tag >> 2) & 7) + 4
            off = ((tag >> 5) << 8) | b[p]
            p += 1
        elif kind == 2:
            ln = (tag >> 2) + 1
            off = int.from_bytes(b[p:p + 2], "little")
            p += 2
        else:
            ln = (tag >> 2) + 1
            off = int.from_bytes(b[p:p + 4], "little")
            p += 4
        start = len(out) - off
        if off == 0 or start < 0:
            raise ValueError("corrupt snappy data")
        if off >= ln:
            out += out[start:start + ln]
        else:
            chunk = bytes(out[start:])
            out += (chunk * (ln // off + 1))[:ln]
    if len(out) != size:
        raise ValueError("corrupt snappy data")
    return bytes(out)


def _block(data: bytes, off: int, size: int) -> bytes:
    raw, kind = data[off:off + size], data[off + size]
    return snappy_decompress(raw) if kind == 1 else raw


def _entries(block: bytes):
    end = len(block) - 4 - 4 * struct.unpack_from("<I", block, len(block) - 4)[0]
    p, key = 0, b""
    while p < end:
        shared, p = _varint(block, p)
        unshared, p = _varint(block, p)
        vlen, p = _varint(block, p)
        key = key[:shared] + block[p:p + unshared]
        p += unshared
        yield key, block[p:p + vlen]
        p += vlen


def _table(data: bytes, wanted: set[bytes]):
    """Yield (user_key, sequence, type, value) for the wanted keys. Only blocks that can hold them are unpacked."""
    if len(data) < 48 or struct.unpack_from("<Q", data, len(data) - 8)[0] != _MAGIC:
        return
    footer = data[-48:]
    _, p = _varint(footer, 0)
    _, p = _varint(footer, p)
    ioff, p = _varint(footer, p)
    isize, p = _varint(footer, p)
    previous = b""
    for last, handle in _entries(_block(data, ioff, isize)):
        last = last[:-8]
        if any(previous <= k <= last for k in wanted):
            off, q = _varint(handle, 0)
            size, _ = _varint(handle, q)
            for key, value in _entries(_block(data, off, size)):
                if key[:-8] in wanted:
                    trailer = struct.unpack("<Q", key[-8:])[0]
                    yield key[:-8], trailer >> 8, trailer & 0xFF, value
        previous = last


def _log(data: bytes, wanted: set[bytes]):
    p, record = 0, b""
    while p + 7 <= len(data):
        left = 32768 - p % 32768
        if left < 7:
            p += left
            continue
        length, kind = struct.unpack_from("<HB", data, p + 4)
        if kind == 0:
            p += left
            continue
        part = data[p + 7:p + 7 + length]
        p += 7 + length
        record = part if kind in (1, 2) else record + part
        if kind not in (1, 4) or len(record) < 12:
            continue
        try:
            seq, count = struct.unpack_from("<QI", record)
            q = 12
            for i in range(count):
                op = record[q]
                klen, q = _varint(record, q + 1)
                key = record[q:q + klen]
                q += klen
                value = b""
                if op == 1:
                    vlen, q = _varint(record, q)
                    value = record[q:q + vlen]
                    q += vlen
                if key in wanted:
                    yield key, seq + i, op, value
        except IndexError:
            return  # the last record is still being written


def read_items(leveldb: Path, names: list[str]) -> dict[str, str]:
    """Return the newest value of each named local storage item over the Stremio origins."""
    wanted = {}
    for origin in ORIGINS:
        for name in names:
            wanted[b"_" + origin.encode() + b"\x00\x01" + name.encode("latin-1")] = name
    keys = set(wanted)
    for attempt in range(3):
        newest: dict[str, tuple[int, int, bytes]] = {}
        try:
            for path in sorted(leveldb.iterdir()):
                if path.suffix not in (".ldb", ".log", ".sst"):
                    continue
                data = path.read_bytes()
                reader = _log if path.suffix == ".log" else _table
                for key, seq, kind, value in reader(data, keys):
                    name = wanted[key]
                    if name not in newest or seq > newest[name][0]:
                        newest[name] = (seq, kind, value)
        except FileNotFoundError:
            continue  # LevelDB compacted its files during the read
        out = {}
        for name, (_, kind, value) in newest.items():
            if kind == 1 and value:
                out[name] = value[1:].decode("utf-16-le" if value[0] == 0 else "latin-1", "replace")
        return out
    return {}
