"""Decode Linux 4.9 ARM64 kallsyms (base-relative, 0x100-aligned, u64 markers).

Original clean-room MIT implementation for Goggles 2 (e3t_zv900, build 19109 /
Linux 4.9.130-rt125-gcc9451ce). No DJI firmware or binaries are bundled.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from struct import unpack_from

from .constants import G2BuildProfile, detect_kernel_profile


@dataclass(frozen=True)
class Symbol:
    address: int
    kind: str
    name: str


class SymbolMap:
    """Indexed view of the decoded G2 Linux 4.9 kernel symbol table."""

    def __init__(self, symbols: list[Symbol], map_sha256: str, profile: G2BuildProfile) -> None:
        self.symbols = symbols
        self.sha256 = map_sha256
        self.profile = profile
        self.by_address: dict[int, list[Symbol]] = defaultdict(list)
        self.by_name: dict[str, list[Symbol]] = defaultdict(list)
        for sym in symbols:
            self.by_address[sym.address].append(sym)
            self.by_name[sym.name].append(sym)
        self.addresses = sorted(self.by_address)
        self.base = self.unique("_text").address

    def unique(self, name: str) -> Symbol:
        matches = self.by_name[name]
        if len(matches) != 1:
            raise ValueError(f"Expected a unique symbol for {name!r}, found {len(matches)}")
        return matches[0]

    def containing(self, address: int) -> Symbol:
        idx = bisect_right(self.addresses, address) - 1
        if idx < 0:
            raise ValueError(f"Address {address:#x} precedes kernel _text")
        return self.by_address[self.addresses[idx]][0]

    def offset(self, name: str) -> int:
        return self.unique(name).address - self.base

    def check_instructions(
        self, image: bytes | bytearray, name: str, rel_offset: int, expected_hex: str
    ) -> None:
        start = self.offset(name) + rel_offset
        expected = bytes.fromhex(expected_hex)
        actual = bytes(image[start:start + len(expected)])
        if actual != expected:
            raise ValueError(
                f"Instruction witness mismatch at {name}+{rel_offset:#x} (image offset {start:#x}): "
                f"expected {expected.hex()}, got {actual.hex()}"
            )


def decode_kallsyms(
    image: bytes | bytearray,
    profile: G2BuildProfile,
    *,
    verify_banner: bool = True,
    verify_sha256: bool = True,
) -> SymbolMap:
    """Decode and verify the Linux 4.9 base-relative kallsyms table."""
    expected_size = profile.layout.image_size
    if len(image) != expected_size or image[56:60] != b"ARM\x64":
        raise ValueError(
            f"Expected a {expected_size:,}-byte G2 ARM64 kernel dump "
            f"with ARMd magic (got {len(image):,} bytes)"
        )
    if verify_banner:
        detect_kernel_profile(image, profile)

    count_at = profile.kallsyms_num_syms_at
    rel_base_at = profile.kallsyms_relative_base_at
    offsets_at = profile.kallsyms_offsets_at
    names_at = profile.kallsyms_names_at
    markers_at = profile.kallsyms_markers_at
    tok_at = profile.kallsyms_token_table_at
    tok_idx_at = profile.kallsyms_token_index_at

    count, = unpack_from("<I", image, count_at)
    rel_base, = unpack_from("<Q", image, rel_base_at)
    if rel_base != profile.kallsyms_relative_base or count != profile.kallsyms_symbol_count:
        raise ValueError(
            f"Unexpected kallsyms header for G2 build {profile.build_incremental}: "
            f"base={rel_base:#x} count={count} "
            f"(expected {profile.kallsyms_relative_base:#x} / {profile.kallsyms_symbol_count})"
        )
    if count <= 0 or offsets_at + count * 4 > len(image):
        raise ValueError("kallsyms offsets table out of bounds")

    offsets = unpack_from(f"<{count}i", image, offsets_at)
    if offsets[0] < 0 or tuple(sorted(offsets)) != offsets or offsets[-1] >= len(image):
        raise ValueError("Unexpected kallsyms address ordering or range")

    cursor = names_at
    encoded_names: list[bytes] = []
    expected_markers: list[int] = []
    for index in range(count):
        if cursor >= len(image):
            raise ValueError("Truncated kallsyms names table")
        if index % 256 == 0:
            expected_markers.append(cursor - names_at)
        length = image[cursor]
        end = cursor + 1 + length
        if end > len(image):
            raise ValueError("Truncated kallsyms compressed name entry")
        encoded_names.append(bytes(image[cursor + 1:end]))
        cursor = end

    if markers_at + 8 * len(expected_markers) > len(image):
        raise ValueError("kallsyms u64 markers table out of bounds")
    markers = unpack_from(f"<{len(expected_markers)}Q", image, markers_at)
    if markers != tuple(expected_markers):
        raise ValueError("Compressed kallsyms names disagree with u64 marker table")

    tokens: list[bytes] = []
    expected_indices: list[int] = []
    tcur = tok_at
    for _ in range(256):
        if tcur >= len(image):
            raise ValueError("Truncated kallsyms token table")
        expected_indices.append(tcur - tok_at)
        end = image.index(b"\0", tcur)
        tokens.append(bytes(image[tcur:end]))
        tcur = end + 1

    if tok_idx_at + 512 > len(image):
        raise ValueError("kallsyms token index table out of bounds")
    indices = unpack_from("<256H", image, tok_idx_at)
    if indices != tuple(expected_indices):
        raise ValueError("kallsyms token table disagrees with token index table")

    symbols: list[Symbol] = []
    hasher = sha256()
    for off, encoded in zip(offsets, encoded_names, strict=True):
        decoded = b"".join(tokens[t] for t in encoded).decode("ascii")
        if len(decoded) < 2 or not decoded[0].isalpha() or not decoded.isprintable():
            raise ValueError(f"Invalid decoded symbol at image offset {off:#x}")
        addr = rel_base + off
        kind, name = decoded[0], decoded[1:]
        symbols.append(Symbol(addr, kind, name))
        hasher.update(f"{addr:016x} {kind} {name}\n".encode("ascii"))

    digest = hasher.hexdigest()
    if verify_sha256 and digest != profile.system_map_sha256:
        raise ValueError(
            f"Decoded System.map SHA-256 mismatch for G2 build {profile.build_incremental}: "
            f"got {digest}, expected {profile.system_map_sha256}"
        )
    return SymbolMap(symbols, digest, profile)
