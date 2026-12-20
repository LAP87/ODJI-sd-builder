"""Deterministic newc CPIO/gzip packing helpers used for initramfs payloads."""
from __future__ import annotations

import gzip


def newc_entry(
    inode: int,
    name: str,
    mode: int,
    data: bytes = b"",
    device: tuple[int, int] = (0, 0),
) -> bytes:
    encoded = name.encode("ascii") + b"\0"
    header = (
        f"070701{inode:08x}{mode:08x}{0:08x}{0:08x}{1:08x}{0:08x}"
        f"{len(data):08x}{0:08x}{0:08x}{device[0]:08x}{device[1]:08x}"
        f"{len(encoded):08x}{0:08x}"
    ).encode("ascii")
    out = header + encoded
    out += bytes(-len(out) % 4)
    out += data
    out += bytes(-len(data) % 4)
    return out


def pack_newc_gzip(entries: list[tuple[str, int, bytes, tuple[int, int]]]) -> bytes:
    """Pack ordered (name, mode, data, device) entries as a deterministic .cpio.gz."""
    raw = b"".join(
        newc_entry(inode, name, mode, data, device)
        for inode, (name, mode, data, device) in enumerate(entries, 1)
    )
    raw += newc_entry(len(entries) + 1, "TRAILER!!!", 0)
    return gzip.compress(raw, mtime=0)


def read_cpio_newc(archive_gz: bytes) -> dict[str, tuple[int, bytes, tuple[int, int]]]:
    raw = gzip.decompress(archive_gz)
    pos = 0
    entries: dict[str, tuple[int, bytes, tuple[int, int]]] = {}
    while pos < len(raw):
        if raw[pos:pos + 6] != b"070701":
            raise ValueError(f"Unsupported CPIO magic at {pos:#x}")
        mode = int(raw[pos + 14:pos + 22], 16)
        filesize = int(raw[pos + 54:pos + 62], 16)
        rmajor = int(raw[pos + 78:pos + 86], 16)
        rminor = int(raw[pos + 86:pos + 94], 16)
        namesize = int(raw[pos + 94:pos + 102], 16)
        pos += 110
        name = raw[pos:pos + namesize - 1].decode("utf-8", errors="surrogateescape")
        pos = (pos + namesize + 3) & ~3
        data = raw[pos:pos + filesize]
        pos = (pos + filesize + 3) & ~3
        if name == "TRAILER!!!":
            break
        entries[name] = (mode, data, (rmajor, rminor))
    return entries
