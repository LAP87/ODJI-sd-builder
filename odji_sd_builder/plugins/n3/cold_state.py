"""Apply declarative symbolic cold-state resets to a supported retail kernel Image.

Adapted from earlynerd/second-sight (MIT), g3_sd_os/cold_state.py, for N3
build 29024. Copyright (c) 2026 Second Sight contributors. See
plugins/n3/NOTICE.md.

Every rule in cold_state_rules.json represents a pure Linux 5.4.123-rt59 cold
initializer (zero, self-linked LIST_HEAD, kernel symbol pointer, rodata C-string
pointer, constant byte fill, or static integer constant). No proprietary binary
data is embedded.

Build-specific adaptations (symbol aliases, anonymous-symbol image_offset
remaps, G3-only rule skips, and extra rules for drivers only present in a
newer build) are declarative in cold_state_overrides.json.
"""

from __future__ import annotations

import json
from pathlib import Path
from struct import pack_into

from .kallsyms import SymbolMap


RULES_PATH = Path(__file__).with_name("cold_state_rules.json")
OVERRIDES_PATH = Path(__file__).with_name("cold_state_overrides.json")


def load_rules(path: Path = RULES_PATH, release: str | None = None) -> list[dict]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    releases = set(doc.get("supported_releases", ()))
    if not releases and doc.get("stock_release"):
        releases = {doc["stock_release"]}
    if not releases:
        raise ValueError("cold_state_rules.json declares no supported releases")
    if release is not None and release not in releases:
        raise ValueError(f"cold_state_rules.json does not support release {release!r}")
    rules = doc["rules"]
    if len(rules) != doc.get("rule_count"):
        raise ValueError("cold_state_rules.json rule_count disagrees with rules list")
    return rules


def load_overrides(release: str, path: Path = OVERRIDES_PATH) -> dict:
    if not path.exists():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    overrides = doc.get(release, {})
    if not isinstance(overrides, dict):
        raise ValueError(f"Invalid cold-state override entry for {release!r}")
    return overrides


def _remap_lookup(overrides: dict) -> dict[tuple[str, int], int]:
    result: dict[tuple[str, int], int] = {}
    for item in overrides.get("image_offset_remaps", ()):
        key = (item["symbol"], int(item["source_base"], 0))
        if key in result:
            raise ValueError(f"Duplicate cold-state image_offset remap: {key!r}")
        result[key] = int(item["target_base"], 0)
    return result


def _resolve_rule_offset(rule: dict, symbols: SymbolMap, remaps: dict[tuple[str, int], int]) -> tuple[int, bool]:
    sym_name = symbols.profile.symbol_aliases.get(rule["symbol"], rule["symbol"])
    if "image_offset" in rule:
        off = int(rule["image_offset"])
        field = int(rule["field_offset"])
        remap_key = (rule["symbol"], off - field)
        remapped = False
        if remap_key in remaps:
            off = remaps[remap_key] + field
            remapped = True
        sym = symbols.containing(symbols.base + off)
        if sym.name != sym_name or (symbols.base + off - sym.address) != field:
            raise ValueError(f"Cold-state rule symbol mismatch at {off:#x}: {rule}")
        return off, remapped
    return symbols.offset(sym_name) + int(rule["field_offset"]), False


def _find_rodata_cstr(image: bytearray, symbols: SymbolMap, text: str) -> int:
    """Locate a NUL-terminated ASCII C string inside kernel .rodata and return its VA."""
    lo = symbols.offset("_etext")
    hi = symbols.offset("__start_ro_after_init")
    needle = b"\0" + text.encode("ascii") + b"\0"
    pos = bytes(image).find(needle, lo, hi)
    if pos < 0:
        raise ValueError(f"Could not locate rodata C-string {text!r} in {lo:#x}..{hi:#x}")
    return symbols.base + pos + 1


def _apply_op(image: bytearray, symbols: SymbolMap, off: int, rule: dict) -> str:
    op = rule["op"]
    if op == "zero":
        size = int(rule["size"])
        image[off:off + size] = bytes(size)
    elif op == "fill":
        size = int(rule["size"])
        image[off:off + size] = bytes([int(rule["byte"])]) * size
    elif op == "self_list":
        va = symbols.base + off
        pack_into("<QQ", image, off, va, va)
    elif op == "sym_ptr":
        tgt_name = symbols.profile.symbol_aliases.get(rule["target"], rule["target"])
        if "target_image_offset" in rule:
            tva = symbols.base + int(rule["target_image_offset"])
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
    return op


def apply_cold_state(image: bytearray, symbols: SymbolMap, rules_path: Path = RULES_PATH) -> dict:
    """Reset runtime-mutated kernel state (page tables, BSS, and initialized data) to cold defaults."""
    base = symbols.base
    layout = symbols.profile.layout

    # 1. Clear inherited idmap_pg_dir and swapper_pg_dir (build-specific offsets)
    image[layout.idmap_pg_dir_offset:layout.idmap_pg_dir_offset + layout.idmap_pg_dir_size] = bytes(
        layout.idmap_pg_dir_size
    )
    image[layout.swapper_pg_dir_offset:layout.swapper_pg_dir_offset + layout.swapper_pg_dir_size] = bytes(
        layout.swapper_pg_dir_size
    )

    # 2. Zero BSS (__mmuoff_data_end .. end of Image) for boot-to-boot determinism
    bss_start = symbols.offset("__mmuoff_data_end")
    bss_size = len(image) - bss_start
    image[bss_start:] = bytes(bss_size)

    # 3. Apply declarative symbolic cold-state rules across ro_after_init, init_data, and data
    overrides = load_overrides(symbols.profile.kernel_release)
    skip_symbols = set(overrides.get("skip_rule_symbols", ()))
    remaps = _remap_lookup(overrides)
    rules = load_rules(rules_path, release=symbols.profile.kernel_release)
    counts: dict[str, int] = {}
    applied = 0
    skipped = 0
    remapped = 0
    for rule in rules:
        if rule["symbol"] in skip_symbols:
            skipped += 1
            continue
        off, was_remapped = _resolve_rule_offset(rule, symbols, remaps)
        op = _apply_op(image, symbols, off, rule)
        counts[op] = counts.get(op, 0) + 1
        applied += 1
        remapped += int(was_remapped)

    extra_applied = 0
    for rule in overrides.get("extra_rules", ()):
        if "image_offset" in rule:
            off, was_remapped = _resolve_rule_offset(rule, symbols, remaps)
        else:
            sym_name = symbols.profile.symbol_aliases.get(rule["symbol"], rule["symbol"])
            off = symbols.offset(sym_name) + int(rule["field_offset"])
            was_remapped = False
        op = _apply_op(image, symbols, off, rule)
        counts[op] = counts.get(op, 0) + 1
        extra_applied += 1
        remapped += int(was_remapped)

    return {
        "rules_applied": applied + extra_applied,
        "base_rules_applied": applied,
        "rules_skipped": skipped,
        "extra_rules_applied": extra_applied,
        "image_offset_remapped": remapped,
        "op_counts": counts,
        "idmap_cleared": hex(layout.idmap_pg_dir_offset),
        "idmap_cleared_size": hex(layout.idmap_pg_dir_size),
        "swapper_cleared": hex(layout.swapper_pg_dir_offset),
        "swapper_cleared_size": hex(layout.swapper_pg_dir_size),
        "bss_zeroed_bytes": bss_size,
    }
