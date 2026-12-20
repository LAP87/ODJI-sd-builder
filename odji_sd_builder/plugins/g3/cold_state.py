# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
"""Apply declarative symbolic cold-state resets to a supported retail kernel Image.

Adapted from earlynerd/second-sight (g3_sd_os/cold_state.py), MIT License,
Copyright (c) 2026 Second Sight contributors.
See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.

Every rule in cold_state_rules.json represents a pure Linux 5.4.123-rt59 cold
initializer (zero, self-linked LIST_HEAD, kernel symbol pointer, rodata C-string
pointer, constant byte fill, or static integer constant). No proprietary binary
data is embedded.
"""

from __future__ import annotations

import json
from pathlib import Path
from struct import pack_into

from .constants import load_build_profiles
from .kallsyms import SymbolMap


RULES_PATH = Path(__file__).with_name("cold_state_rules.json")

# Page tables cleared before entry so head.S builds fresh identity/swapper maps
IDMAP_PG_DIR_OFFSET = 0x00E51000
IDMAP_PG_DIR_SIZE = 0x3000
SWAPPER_PG_DIR_OFFSET = 0x00E55000
SWAPPER_PG_DIR_SIZE = 0x1000

def load_rules(path: Path = RULES_PATH) -> list[dict]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    supported_releases = {p.kernel_release for p in load_build_profiles().values()}
    releases = set(doc.get("supported_releases", ()))
    if not releases and doc.get("stock_release"):
        releases = {doc["stock_release"]}
    if not releases or not releases.issubset(supported_releases):
        raise ValueError(f"cold_state_rules.json unsupported releases: {sorted(releases)!r}")
    rules = doc["rules"]
    if len(rules) != doc.get("rule_count"):
        raise ValueError("cold_state_rules.json rule_count disagrees with rules list")
    return rules


def _resolve_rule_offset(rule: dict, symbols: SymbolMap) -> int:
    sym_name = symbols.profile.symbol_aliases.get(rule["symbol"], rule["symbol"])
    if "image_offset" in rule:
        off = int(rule["image_offset"])
        sym = symbols.containing(symbols.base + off)
        if sym.name != sym_name or (symbols.base + off - sym.address) != rule["field_offset"]:
            raise ValueError(f"Cold-state rule symbol mismatch at {off:#x}: {rule}")
        return off
    return symbols.offset(sym_name) + int(rule["field_offset"])


def _find_rodata_cstr(image: bytearray, symbols: SymbolMap, text: str) -> int:
    """Locate a NUL-terminated ASCII C string inside kernel .rodata and return its VA."""
    lo = symbols.offset("_etext")
    hi = symbols.offset("__start_ro_after_init")
    needle = b"\0" + text.encode("ascii") + b"\0"
    pos = bytes(image).find(needle, lo, hi)
    if pos < 0:
        raise ValueError(f"Could not locate rodata C-string {text!r} in {lo:#x}..{hi:#x}")
    return symbols.base + pos + 1


def apply_cold_state(image: bytearray, symbols: SymbolMap, rules_path: Path = RULES_PATH) -> dict:
    """Reset runtime-mutated kernel state (page tables, BSS, and initialized data) to cold defaults."""
    base = symbols.base

    # 1. Clear inherited idmap_pg_dir and swapper_pg_dir
    image[IDMAP_PG_DIR_OFFSET:IDMAP_PG_DIR_OFFSET + IDMAP_PG_DIR_SIZE] = bytes(IDMAP_PG_DIR_SIZE)
    image[SWAPPER_PG_DIR_OFFSET:SWAPPER_PG_DIR_OFFSET + SWAPPER_PG_DIR_SIZE] = bytes(SWAPPER_PG_DIR_SIZE)

    # 2. Zero BSS (__mmuoff_data_end .. end of Image) for boot-to-boot determinism
    bss_start = symbols.offset("__mmuoff_data_end")
    bss_size = len(image) - bss_start
    image[bss_start:] = bytes(bss_size)

    # 3. Apply declarative symbolic cold-state rules across ro_after_init, init_data, and data
    rules = load_rules(rules_path)
    counts: dict[str, int] = {}
    for rule in rules:
        off = _resolve_rule_offset(rule, symbols)
        op = rule["op"]
        counts[op] = counts.get(op, 0) + 1
        if op == "zero":
            size = int(rule["size"])
            image[off:off + size] = bytes(size)
        elif op == "fill":
            size = int(rule["size"])
            image[off:off + size] = bytes([int(rule["byte"])]) * size
        elif op == "self_list":
            va = base + off
            pack_into("<QQ", image, off, va, va)
        elif op == "sym_ptr":
            tgt_name = symbols.profile.symbol_aliases.get(rule["target"], rule["target"])
            if "target_image_offset" in rule:
                tva = base + int(rule["target_image_offset"])
                tsym = symbols.containing(tva)
                if tsym.name != tgt_name or (tva - tsym.address) != rule["addend"]:
                    raise ValueError(f"Cold-state target mismatch: {rule}")
            else:
                tva = symbols.unique(tgt_name).address + int(rule["addend"])
            pack_into("<Q", image, off, tva)
        elif op == "rodata_str":
            tva = _find_rodata_cstr(image, symbols, str(rule["value"]))
            pack_into("<Q", image, off, tva)
        elif op == "u64":
            pack_into("<Q", image, off, int(rule["value"]))
        elif op == "u32":
            pack_into("<I", image, off, int(rule["value"]))
        elif op == "u8":
            image[off] = int(rule["value"])
        else:
            raise ValueError(f"Unknown cold-state op: {op!r}")

    return {
        "rules_applied": len(rules),
        "op_counts": counts,
        "idmap_cleared": hex(IDMAP_PG_DIR_OFFSET),
        "swapper_cleared": hex(SWAPPER_PG_DIR_OFFSET),
        "bss_zeroed_bytes": bss_size,
    }
