"""Generic, local-only custom-OS overlay validation, staging and host baking.

An overlay is a user-supplied directory plus a JSON manifest: a list of files
(and optional directories) with mandatory mode, ownership, label, size and
SHA-256.  Nothing in this module ships or embeds payloads; the manifest and
payload files stay local to the owner.  Target paths are restricted by a
profile-declared policy (defaults: flat ``/vendor`` and tree ``/data``);
``/system``, ``/boot``, ``/cache`` and kernel pseudo-filesystems are always
forbidden.  Validation and copying never traverse symlinks.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .artifacts import sha256_bytes, sha256_file

SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_PATH_LENGTH = 4096

# Write targets that are never allowed, independent of profile policy.
FORBIDDEN_TARGET_ROOTS = (
    "/system",
    "/boot",
    "/cache",
    "/dev",
    "/proc",
    "/sys",
)

_COMPONENT_RE = re.compile(r"^[A-Za-z0-9._+][A-Za-z0-9._+-]*$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_MODE_RE = re.compile(r"^[0-7]{3,4}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_LABEL_TOKEN_RE = re.compile(r"^[A-Za-z0-9_]+$")
_SELINUX_CONTEXT_RE = re.compile(r"^u:object_r:([A-Za-z0-9_]+):s0$")


class OverlayError(ValueError):
    """Overlay manifest, profile policy or staging input is invalid (fail closed)."""


@dataclass(frozen=True)
class RootPolicy:
    root: str
    allow_dirs: bool
    flat_only: bool
    allowed_modes: frozenset[str]
    allowed_dir_modes: frozenset[str]
    allowed_labels: Mapping[str, str]  # short type -> full SELinux context
    forbidden_targets: frozenset[str]
    preserved_sha256: Mapping[str, str]  # path relative to root -> sha256
    shell_tmp_prefix: str | None = None
    shell_tmp_label: str | None = None  # short label type


@dataclass(frozen=True)
class OverlayPolicy:
    schema_version: int
    supported_kinds: tuple[str, ...] | None
    allowed_roots: tuple[str, ...]
    roots: Mapping[str, RootPolicy]
    boot: dict[str, Any] | None = None
    raw_custom_os: dict[str, Any] | None = None


@dataclass(frozen=True)
class OverlayFile:
    src: str
    target: str
    root: str
    mode: str
    uid: int
    gid: int
    label: str
    selinux_context: str
    size: int
    sha256: str


@dataclass(frozen=True)
class OverlayDir:
    target: str
    root: str
    mode: str
    uid: int
    gid: int
    label: str
    selinux_context: str


@dataclass(frozen=True)
class OverlayManifest:
    schema_version: int
    name: str
    version: str
    kind: str
    provenance: dict[str, Any]
    boot: dict[str, Any]
    notes: tuple[str, ...]
    files: tuple[OverlayFile, ...]
    dirs: tuple[OverlayDir, ...]


@dataclass(frozen=True)
class ValidatedOverlay:
    manifest: OverlayManifest
    policy: OverlayPolicy
    manifest_path: Path
    overlay_root: Path
    manifest_sha256: str
    overlay_digest: str


# ---------------------------------------------------------------------------
# Small validation helpers


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _has_control(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _require_string(value: Any, what: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise OverlayError(f"{what} must be a string")
    if not allow_empty and not value:
        raise OverlayError(f"{what} must not be empty")
    if _has_control(value):
        raise OverlayError(f"{what} contains control characters")
    if len(value) > 512:
        raise OverlayError(f"{what} is too long")
    return value


def _require_token(value: Any, what: str) -> str:
    text = _require_string(value, what)
    if not _TOKEN_RE.match(text):
        raise OverlayError(f"{what} has unsupported characters: {text!r}")
    return text


def _parse_mode(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _MODE_RE.match(value):
        raise OverlayError(f"{what} must be a 3-4 digit octal string, got {value!r}")
    mode = int(value, 8)
    if mode > 0o777:
        raise OverlayError(f"{what} must not set special permission bits")
    return f"{mode:04o}"


def _parse_id(value: Any, what: str) -> int:
    if not _is_int(value) or value < 0 or value > 0xFFFFFFFF:
        raise OverlayError(f"{what} must be a non-negative 32-bit integer")
    return value


def _parse_sha256(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.match(value):
        raise OverlayError(f"{what} must be 64 hexadecimal characters")
    return value.lower()


def _parse_size(value: Any, what: str) -> int:
    if not _is_int(value) or value < 0:
        raise OverlayError(f"{what} must be a non-negative integer")
    return value


def _normalize_label(value: Any, what: str) -> tuple[str, str]:
    text = _require_string(value, what)
    match = _SELINUX_CONTEXT_RE.match(text)
    if text.startswith("u:object_r:"):
        if not match:
            raise OverlayError(f"{what} is not a valid u:object_r:<type>:s0 context")
        return match.group(1), text
    if not _LABEL_TOKEN_RE.match(text):
        raise OverlayError(f"{what} is not a valid SELinux type name")
    return text, f"u:object_r:{text}:s0"


def _normalize_abs_path(value: Any, what: str, *, allow_root: bool = False) -> str:
    text = _require_string(value, what)
    if len(text) > MAX_PATH_LENGTH:
        raise OverlayError(f"{what} is too long")
    if "\\" in text:
        raise OverlayError(f"{what} must use forward slashes")
    if not text.startswith("/"):
        raise OverlayError(f"{what} must be an absolute path")
    if text == "/":
        if allow_root:
            return "/"
        raise OverlayError(f"{what} must not be the filesystem root")
    if text.endswith("/") or "//" in text:
        raise OverlayError(f"{what} must be normalized without trailing/duplicate slashes")
    parts = text.split("/")[1:]
    for part in parts:
        if part in {"", ".", ".."} or not _COMPONENT_RE.match(part):
            raise OverlayError(f"{what} contains an unsafe path component: {part!r}")
    return "/" + "/".join(parts)


def _normalize_rel_path(value: Any, what: str) -> str:
    text = _require_string(value, what)
    if len(text) > MAX_PATH_LENGTH:
        raise OverlayError(f"{what} is too long")
    if "\\" in text:
        raise OverlayError(f"{what} must use forward slashes")
    if text.startswith("/"):
        raise OverlayError(f"{what} must be relative to the overlay root")
    if text.endswith("/") or "//" in text:
        raise OverlayError(f"{what} must be normalized without trailing/duplicate slashes")
    parts = text.split("/")
    for part in parts:
        if part in {"", ".", ".."} or not _COMPONENT_RE.match(part):
            raise OverlayError(f"{what} contains an unsafe path component: {part!r}")
    return "/".join(parts)


def _is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def _under_forbidden(path: str) -> bool:
    return any(_is_within(path, root) for root in FORBIDDEN_TARGET_ROOTS)


def _normalize_notes(value: Any, what: str) -> list[str]:
    if isinstance(value, str):
        return [_require_string(value, what)]
    if isinstance(value, (list, tuple)):
        return [_require_string(item, f"{what}[{i}]") for i, item in enumerate(value)]
    raise OverlayError(f"{what} must be a string or list of strings")


# ---------------------------------------------------------------------------
# Profile policy


def custom_os_profile_defaults() -> dict[str, Any]:
    """Return the generic default profile custom_os block (for documentation/tools)."""
    return {
        "schema_version": SCHEMA_VERSION,
        "supported_kinds": None,
        "vendor": {
            "dir": "/vendor",
            "flat_only": True,
            "allow_dirs": False,
            "label": "vendor_file",
            "allowed_modes": ["0644", "0755"],
            "forbidden_dests": [],
            "preserve_files_sha256": {},
        },
        "data": {
            "dir": "/data",
            "allow_dirs": True,
            "default_label": "system_data_file",
            "shell_tmp_label": "shell_data_file",
            "default_mode": "0771",
            "allowed_modes": ["0600", "0640", "0644", "0755", "0771"],
            "dir_modes": ["0700", "0750", "0755", "0770", "0771"],
            "shell_tmp_prefix": "/data/local/tmp",
            "forbidden_dests": [],
            "preserve_files_sha256": {},
        },
    }


def _parse_mode_list(value: Any, what: str, default: Sequence[str]) -> list[str]:
    if value is None:
        value = list(default)
    if not isinstance(value, (list, tuple)) or not value:
        raise OverlayError(f"{what} must be a non-empty list of octal mode strings")
    modes = []
    for index, item in enumerate(value):
        mode = _parse_mode(item, f"{what}[{index}]")
        if mode not in modes:
            modes.append(mode)
    return modes


def _parse_labels(
    raw: Mapping[str, Any], what: str, default: str
) -> dict[str, str]:
    specs: list[Any] = []
    for key in ("label", "default_label", "shell_tmp_label"):
        if key in raw and raw[key] is not None:
            specs.append(raw[key])
    if "allowed_labels" in raw and raw["allowed_labels"] is not None:
        allowed = raw["allowed_labels"]
        if not isinstance(allowed, (list, tuple)) or not allowed:
            raise OverlayError(f"{what}.allowed_labels must be a non-empty list")
        specs.extend(allowed)
    if not specs:
        specs = [default]
    labels: dict[str, str] = {}
    for index, spec in enumerate(specs):
        short, context = _normalize_label(spec, f"{what}.label[{index}]")
        if short in labels and labels[short] != context:
            raise OverlayError(f"{what} maps label {short!r} to conflicting contexts")
        labels[short] = context
    return labels


def _parse_forbidden_dests(
    value: Any, what: str, root: str
) -> set[str]:
    if value is None:
        return set()
    if not isinstance(value, (list, tuple)):
        raise OverlayError(f"{what} must be a list of absolute target paths")
    forbidden: set[str] = set()
    for index, item in enumerate(value):
        target = _normalize_abs_path(item, f"{what}[{index}]")
        if not _is_within(target, root) or target == root:
            raise OverlayError(f"{what}[{index}] must be below root {root}")
        if _under_forbidden(target):
            raise OverlayError(f"{what}[{index}] targets a forbidden root")
        forbidden.add(target)
    return forbidden


def _parse_preserved_sha256(
    value: Any, what: str, root: str
) -> tuple[dict[str, str], set[str]]:
    if value is None:
        return {}, set()
    if not isinstance(value, Mapping):
        raise OverlayError(f"{what} must be an object mapping relative paths to sha256")
    preserved: dict[str, str] = {}
    forbidden: set[str] = set()
    for raw_rel, raw_hash in value.items():
        rel = _normalize_rel_path(raw_rel, f"{what} key")
        digest = _parse_sha256(raw_hash, f"{what}[{rel!r}]")
        preserved[rel] = digest
        target = f"{root}/{rel}"
        if _under_forbidden(target):
            raise OverlayError(f"{what} path {rel!r} is under a forbidden root")
        forbidden.add(target)
    return preserved, forbidden


def _parse_root_block(
    raw: Any, what: str, *, default_dir: str, is_vendor: bool
) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise OverlayError(f"{what} must be an object")
    allowed_keys = {
        "dir", "root", "notes",
        "flat_only", "allow_dirs", "label", "default_label", "shell_tmp_label",
        "allowed_labels", "default_mode", "allowed_modes", "dir_modes",
        "allowed_dir_modes", "forbidden_dests", "preserve_files_sha256",
        "shell_tmp_prefix",
    }
    unknown = sorted(set(raw) - allowed_keys)
    if unknown:
        raise OverlayError(f"{what} has unknown fields: {', '.join(unknown)}")
    if "dir" in raw and "root" in raw:
        raise OverlayError(f"{what} must not set both dir and root")
    root = _normalize_abs_path(raw.get("dir", raw.get("root", default_dir)), f"{what}.dir")
    if _under_forbidden(root):
        raise OverlayError(f"{what}.dir must not be a forbidden target root: {root}")
    if _under_forbidden(root) or root == "/":
        raise OverlayError(f"{what}.dir is invalid: {root}")

    default_flat = is_vendor
    default_modes = ["0644", "0755"] if is_vendor else ["0600", "0640", "0644", "0755", "0771"]
    default_dir_modes = [] if is_vendor else ["0700", "0750", "0755", "0770", "0771"]
    flat_only = raw.get("flat_only", default_flat)
    if not isinstance(flat_only, bool):
        raise OverlayError(f"{what}.flat_only must be a boolean")
    allow_dirs = raw.get("allow_dirs", not flat_only)
    if not isinstance(allow_dirs, bool):
        raise OverlayError(f"{what}.allow_dirs must be a boolean")
    if flat_only and allow_dirs:
        raise OverlayError(f"{what} cannot combine flat_only=true with allow_dirs=true")
    if flat_only and "dir_modes" in raw and raw["dir_modes"]:
        raise OverlayError(f"{what}.dir_modes is meaningless when flat_only=true")
    if not is_vendor and not allow_dirs and raw.get("dir_modes"):
        # Still validate mode strings below; directories are simply refused.
        pass

    allowed_modes = _parse_mode_list(raw.get("allowed_modes"), f"{what}.allowed_modes", default_modes)
    raw_dir_modes = raw.get("dir_modes", raw.get("allowed_dir_modes"))
    if is_vendor and not allow_dirs and raw_dir_modes is not None:
        if not isinstance(raw_dir_modes, (list, tuple)) or raw_dir_modes:
            raise OverlayError(f"{what} cannot allow directory modes when allow_dirs=false")
        allowed_dir_modes: list[str] = []
    else:
        allowed_dir_modes = _parse_mode_list(
            raw_dir_modes, f"{what}.dir_modes", default_dir_modes
        ) if allow_dirs else []

    labels = _parse_labels(
        raw, what, default="vendor_file" if is_vendor else "system_data_file"
    )
    forbidden = _parse_forbidden_dests(raw.get("forbidden_dests"), f"{what}.forbidden_dests", root)
    preserved, preserved_forbidden = _parse_preserved_sha256(
        raw.get("preserve_files_sha256"), f"{what}.preserve_files_sha256", root
    )
    forbidden |= preserved_forbidden

    shell_tmp_prefix: str | None = None
    shell_tmp_label: str | None = None
    if not is_vendor:
        prefix_raw = raw.get("shell_tmp_prefix", "/data/local/tmp")
        if prefix_raw is not None:
            shell_tmp_prefix = _normalize_abs_path(prefix_raw, f"{what}.shell_tmp_prefix")
            if not _is_within(shell_tmp_prefix, root) or shell_tmp_prefix == root:
                raise OverlayError(f"{what}.shell_tmp_prefix must be strictly below {root}")
        shell_raw = raw.get("shell_tmp_label", "shell_data_file")
        if shell_tmp_prefix is not None and shell_raw is not None:
            short, context = _normalize_label(shell_raw, f"{what}.shell_tmp_label")
            if short not in labels:
                labels[short] = context
            shell_tmp_label = short
    if "default_mode" in raw and is_vendor:
        raise OverlayError(f"{what}.default_mode is only valid for data roots")
    if is_vendor:
        default_mode_raw = raw.get("default_mode", "0644")
    else:
        fallback_default = allowed_dir_modes[0] if allowed_dir_modes else allowed_modes[0]
        default_mode_raw = raw.get("default_mode", fallback_default)
    default_mode = _parse_mode(default_mode_raw, f"{what}.default_mode")
    if not is_vendor and default_mode not in allowed_modes and default_mode not in allowed_dir_modes:
        raise OverlayError(f"{what}.default_mode {default_mode} is not an allowed mode")

    normalized: dict[str, Any] = {
        "dir": root,
        "flat_only": flat_only,
        "allow_dirs": allow_dirs,
        "allowed_modes": allowed_modes,
        "dir_modes": allowed_dir_modes,
        "labels": labels,
        "forbidden_dests": sorted(forbidden),
        "preserve_files_sha256": preserved,
    }
    if "notes" in raw:
        normalized["notes"] = _normalize_notes(raw["notes"], f"{what}.notes")
    if is_vendor:
        normalized["label"] = "vendor_file" if "vendor_file" in labels else next(iter(labels))
    else:
        normalized["default_label"] = (
            "system_data_file" if "system_data_file" in labels else next(iter(labels))
        )
        normalized["default_mode"] = default_mode
        normalized["shell_tmp_prefix"] = shell_tmp_prefix
        normalized["shell_tmp_label"] = shell_tmp_label
    return normalized


def _validate_gates(value: Any, what: str) -> Any:
    if not isinstance(value, Mapping):
        raise OverlayError(f"{what} must be an object")
    result: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not _TOKEN_RE.match(key):
            raise OverlayError(f"{what} has an invalid key: {key!r}")
        result[key] = _validate_json_value(item, f"{what}.{key}", path_hint=("path" in key or key.endswith("_state")))
    return result


def _validate_json_value(value: Any, what: str, *, path_hint: bool = False, depth: int = 0) -> Any:
    if depth > 8:
        raise OverlayError(f"{what} is nested too deeply")
    if value is None or isinstance(value, bool) or _is_int(value) or isinstance(value, float):
        return value
    if isinstance(value, str):
        text = _require_string(value, what, allow_empty=True)
        if text.startswith("/"):
            return _normalize_abs_path(text, what)
        if path_hint:
            raise OverlayError(f"{what} must be an absolute path")
        return text
    if isinstance(value, (list, tuple)):
        return [
            _validate_json_value(item, f"{what}[{i}]", path_hint=path_hint, depth=depth + 1)
            for i, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not key or _has_control(key):
                raise OverlayError(f"{what} has an invalid key: {key!r}")
            out[key] = _validate_json_value(item, f"{what}.{key}", depth=depth + 1)
        return out
    raise OverlayError(f"{what} contains a non-JSON value")


def _validate_boot_block(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise OverlayError(f"{what} must be an object")
    result: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not _TOKEN_RE.match(key.replace("-", "_")):
            raise OverlayError(f"{what} has an invalid key: {key!r}")
        path_hint = key in {"script", "rc", "preload", "carrier", "path"} or key.endswith("_path")
        result[key] = _validate_json_value(item, f"{what}.{key}", path_hint=path_hint)
    return result


def _validate_profile_boot(value: Any, allowed_roots: Sequence[str]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise OverlayError("custom_os.boot must be an object")
    allowed_keys = {"handoff_trigger", "service", "script", "carrier", "preload", "gates"}
    unknown = sorted(set(value) - allowed_keys)
    if unknown:
        raise OverlayError(f"custom_os.boot has unknown fields: {', '.join(unknown)}")
    result: dict[str, Any] = {}
    for key in ("handoff_trigger", "service"):
        if key in value:
            result[key] = _require_token(value[key], f"custom_os.boot.{key}")
    for key in ("script", "preload"):
        if key in value:
            path = _normalize_abs_path(value[key], f"custom_os.boot.{key}")
            if _under_forbidden(path) or not any(_is_within(path, root) for root in allowed_roots):
                raise OverlayError(f"custom_os.boot.{key} must be below an allowed writable root")
            result[key] = path
    if "carrier" in value:
        result["carrier"] = _normalize_abs_path(value["carrier"], "custom_os.boot.carrier")
    if "gates" in value:
        result["gates"] = _validate_gates(value["gates"], "custom_os.boot.gates")
    return result


def validate_custom_os_profile(custom_os: Any) -> dict[str, Any] | None:
    """Validate and normalize a profile's optional ``custom_os`` capability block."""
    if custom_os is None:
        return None
    if not isinstance(custom_os, Mapping):
        raise OverlayError("custom_os must be an object")
    allowed_keys = {
        "schema_version", "supported_kinds", "allowed_roots",
        "vendor", "data", "boot", "notes",
    }
    unknown = sorted(set(custom_os) - allowed_keys)
    if unknown:
        raise OverlayError(f"custom_os has unknown fields: {', '.join(unknown)}")
    if not _is_int(custom_os.get("schema_version")) or custom_os["schema_version"] != SCHEMA_VERSION:
        raise OverlayError(f"custom_os.schema_version must be {SCHEMA_VERSION}")

    supported_kinds: list[str] | None = None
    if custom_os.get("supported_kinds") is not None:
        raw_kinds = custom_os["supported_kinds"]
        if not isinstance(raw_kinds, (list, tuple)) or not raw_kinds:
            raise OverlayError("custom_os.supported_kinds must be a non-empty list")
        supported_kinds = []
        for index, item in enumerate(raw_kinds):
            token = _require_token(item, f"custom_os.supported_kinds[{index}]")
            if token in supported_kinds:
                raise OverlayError(f"duplicate custom_os kind: {token}")
            supported_kinds.append(token)

    vendor = _parse_root_block(custom_os.get("vendor"), "custom_os.vendor", default_dir="/vendor", is_vendor=True)
    data = _parse_root_block(custom_os.get("data"), "custom_os.data", default_dir="/data", is_vendor=False)
    vendor_root = vendor["dir"]
    data_root = data["dir"]
    if vendor_root == data_root or _is_within(vendor_root, data_root) or _is_within(data_root, vendor_root):
        raise OverlayError("custom_os vendor and data roots must be distinct and non-overlapping")
    roots = [vendor_root, data_root]
    if custom_os.get("allowed_roots") is not None:
        raw_roots = custom_os["allowed_roots"]
        if not isinstance(raw_roots, (list, tuple)) or not raw_roots:
            raise OverlayError("custom_os.allowed_roots must be a non-empty list")
        explicit = []
        for index, item in enumerate(raw_roots):
            root = _normalize_abs_path(item, f"custom_os.allowed_roots[{index}]")
            if _under_forbidden(root):
                raise OverlayError(f"custom_os.allowed_roots[{index}] is forbidden: {root}")
            if root in explicit:
                raise OverlayError(f"duplicate custom_os.allowed_roots entry: {root}")
            explicit.append(root)
        if set(explicit) != set(roots):
            raise OverlayError(
                "custom_os.allowed_roots must match the configured vendor and data dirs"
            )
        roots = explicit
    else:
        roots = [vendor_root, data_root]

    normalized: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "allowed_roots": roots,
        "vendor": vendor,
        "data": data,
    }
    if supported_kinds is not None:
        normalized["supported_kinds"] = supported_kinds
    if "notes" in custom_os:
        normalized["notes"] = _normalize_notes(custom_os["notes"], "custom_os.notes")
    normalized["boot"] = _validate_profile_boot(custom_os.get("boot"), roots) if custom_os.get("boot") is not None else None
    return normalized


def _root_policy_from_normalized(block: Mapping[str, Any], *, is_vendor: bool) -> RootPolicy:
    labels = dict(block["labels"])
    return RootPolicy(
        root=block["dir"],
        allow_dirs=bool(block["allow_dirs"]),
        flat_only=bool(block["flat_only"]),
        allowed_modes=frozenset(block["allowed_modes"]),
        allowed_dir_modes=frozenset(block.get("dir_modes", [])),
        allowed_labels=labels,
        forbidden_targets=frozenset(block["forbidden_dests"]),
        preserved_sha256=dict(block["preserve_files_sha256"]),
        shell_tmp_prefix=block.get("shell_tmp_prefix") if not is_vendor else None,
        shell_tmp_label=block.get("shell_tmp_label") if not is_vendor else None,
    )


def _default_policy() -> OverlayPolicy:
    vendor = RootPolicy(
        root="/vendor",
        allow_dirs=False,
        flat_only=True,
        allowed_modes=frozenset({"0644", "0755"}),
        allowed_dir_modes=frozenset(),
        allowed_labels={"vendor_file": "u:object_r:vendor_file:s0"},
        forbidden_targets=frozenset(),
        preserved_sha256={},
    )
    data = RootPolicy(
        root="/data",
        allow_dirs=True,
        flat_only=False,
        allowed_modes=frozenset({"0600", "0640", "0644", "0755", "0771"}),
        allowed_dir_modes=frozenset({"0700", "0750", "0755", "0770", "0771"}),
        allowed_labels={
            "system_data_file": "u:object_r:system_data_file:s0",
            "shell_data_file": "u:object_r:shell_data_file:s0",
        },
        forbidden_targets=frozenset(),
        preserved_sha256={},
        shell_tmp_prefix="/data/local/tmp",
        shell_tmp_label="shell_data_file",
    )
    return OverlayPolicy(
        schema_version=SCHEMA_VERSION,
        supported_kinds=None,
        allowed_roots=("/vendor", "/data"),
        roots={"/vendor": vendor, "/data": data},
    )


def default_policy() -> OverlayPolicy:
    return _default_policy()


def _coerce_profile_mapping(profile_data: Any) -> Mapping[str, Any] | None:
    if profile_data is None:
        return None
    if isinstance(profile_data, Mapping):
        return profile_data
    data = getattr(profile_data, "data", None)
    if isinstance(data, Mapping):
        return data
    raise OverlayError("profile_data must be a mapping or profile object")


def policy_from_custom_os(custom_os: Any) -> OverlayPolicy:
    normalized = validate_custom_os_profile(custom_os)
    if normalized is None:
        return _default_policy()
    vendor = _root_policy_from_normalized(normalized["vendor"], is_vendor=True)
    data = _root_policy_from_normalized(normalized["data"], is_vendor=False)
    kinds = normalized.get("supported_kinds")
    return OverlayPolicy(
        schema_version=SCHEMA_VERSION,
        supported_kinds=tuple(kinds) if kinds is not None else None,
        allowed_roots=tuple(normalized["allowed_roots"]),
        roots={vendor.root: vendor, data.root: data},
        boot=copy.deepcopy(normalized.get("boot")) if normalized.get("boot") is not None else None,
        raw_custom_os=copy.deepcopy(normalized),
    )


def policy_from_profile(profile_data: Any) -> OverlayPolicy:
    mapping = _coerce_profile_mapping(profile_data)
    if mapping is None or mapping.get("custom_os") is None:
        return _default_policy()
    return policy_from_custom_os(mapping.get("custom_os"))


# ---------------------------------------------------------------------------
# Overlay manifest schema


def _policy_for_target(policy: OverlayPolicy, target: str, what: str) -> RootPolicy:
    if _under_forbidden(target):
        raise OverlayError(f"{what} targets a forbidden root: {target}")
    matches = [
        root_policy for root in policy.allowed_roots
        for root_policy in (policy.roots.get(root),)
        if root_policy is not None and _is_within(target, root_policy.root)
    ]
    if not matches:
        roots = ", ".join(policy.allowed_roots)
        raise OverlayError(f"{what} {target} is outside allowed target roots ({roots})")
    root_policy = max(matches, key=lambda item: len(item.root))
    if target == root_policy.root:
        raise OverlayError(f"{what} must target a path below {root_policy.root}, not the root itself")
    if root_policy.flat_only and "/" in target[len(root_policy.root) + 1:]:
        raise OverlayError(f"{what} {target} must be a flat file directly under {root_policy.root}")
    if target in root_policy.forbidden_targets:
        raise OverlayError(f"{what} targets a forbidden/preserved path: {target}")
    return root_policy


def _validate_entry_label(
    root_policy: RootPolicy, raw_label: Any, target: str, what: str
) -> tuple[str, str]:
    short, context = _normalize_label(raw_label, what)
    expected = root_policy.allowed_labels.get(short)
    if expected is None or expected != context:
        allowed = ", ".join(sorted(root_policy.allowed_labels))
        raise OverlayError(f"{what} label {short!r} is not allowed for {root_policy.root} ({allowed})")
    if root_policy.shell_tmp_prefix and _is_within(target, root_policy.shell_tmp_prefix):
        if root_policy.shell_tmp_label and short != root_policy.shell_tmp_label:
            raise OverlayError(
                f"{what} {target} is under {root_policy.shell_tmp_prefix} and must use label "
                f"{root_policy.shell_tmp_label!r}, not {short!r}"
            )
    return short, context


def _validate_target_common(
    policy: OverlayPolicy, entry: Mapping[str, Any], what: str, *, is_dir: bool
) -> tuple[str, RootPolicy]:
    target_raw = entry.get("target", entry.get("dest"))
    if "target" in entry and "dest" in entry:
        raise OverlayError(f"{what} must not set both target and dest")
    if target_raw is None:
        raise OverlayError(f"{what} is missing target (or dest)")
    target = _normalize_abs_path(target_raw, f"{what}.target")
    root_policy = _policy_for_target(policy, target, f"{what}.target")
    if is_dir and not root_policy.allow_dirs:
        raise OverlayError(f"{what} {target}: directories are not allowed under {root_policy.root}")
    return target, root_policy


def _entry_uid_gid(entry: Mapping[str, Any], what: str) -> tuple[int, int]:
    uid = _parse_id(entry.get("uid", 0), f"{what}.uid")
    gid = _parse_id(entry.get("gid", 0), f"{what}.gid")
    return uid, gid


def _parse_manifest_dirs(raw_dirs: Any, policy: OverlayPolicy) -> list[OverlayDir]:
    if not isinstance(raw_dirs, (list, tuple)):
        raise OverlayError("manifest dirs/data_dirs must be a list")
    allowed_keys = {"target", "dest", "mode", "uid", "gid", "label"}
    parsed: list[OverlayDir] = []
    for index, entry in enumerate(raw_dirs):
        what = f"dirs[{index}]"
        if not isinstance(entry, Mapping):
            raise OverlayError(f"{what} must be an object")
        unknown = sorted(set(entry) - allowed_keys)
        if unknown:
            raise OverlayError(f"{what} has unknown fields: {', '.join(unknown)}")
        target, root_policy = _validate_target_common(policy, entry, what, is_dir=True)
        if "mode" not in entry:
            raise OverlayError(f"{what} is missing mandatory mode")
        mode = _parse_mode(entry["mode"], f"{what}.mode")
        if mode not in root_policy.allowed_dir_modes:
            raise OverlayError(f"{what}.mode {mode} is not allowed for directories in {root_policy.root}")
        if "label" not in entry:
            raise OverlayError(f"{what} is missing mandatory label")
        short, context = _validate_entry_label(root_policy, entry["label"], target, f"{what}.label")
        uid, gid = _entry_uid_gid(entry, what)
        parsed.append(OverlayDir(
            target=target, root=root_policy.root, mode=mode, uid=uid, gid=gid,
            label=short, selinux_context=context,
        ))
    return parsed


def _parse_manifest_files(raw_files: Any, policy: OverlayPolicy) -> list[OverlayFile]:
    if not isinstance(raw_files, (list, tuple)):
        raise OverlayError("manifest files must be a list")
    allowed_keys = {"src", "target", "dest", "mode", "uid", "gid", "label", "size", "sha256"}
    parsed: list[OverlayFile] = []
    for index, entry in enumerate(raw_files):
        what = f"files[{index}]"
        if not isinstance(entry, Mapping):
            raise OverlayError(f"{what} must be an object")
        unknown = sorted(set(entry) - allowed_keys)
        if unknown:
            raise OverlayError(f"{what} has unknown fields: {', '.join(unknown)}")
        target, root_policy = _validate_target_common(policy, entry, what, is_dir=False)
        if "src" in entry:
            src = _normalize_rel_path(entry["src"], f"{what}.src")
        else:
            src = _normalize_rel_path(target.lstrip("/"), f"{what}.src")
        if "mode" not in entry:
            raise OverlayError(f"{what} is missing mandatory mode")
        mode = _parse_mode(entry["mode"], f"{what}.mode")
        if mode not in root_policy.allowed_modes:
            raise OverlayError(f"{what}.mode {mode} is not allowed for files in {root_policy.root}")
        if "label" not in entry:
            raise OverlayError(f"{what} is missing mandatory label")
        short, context = _validate_entry_label(root_policy, entry["label"], target, f"{what}.label")
        if "size" not in entry:
            raise OverlayError(f"{what} is missing mandatory size")
        size = _parse_size(entry["size"], f"{what}.size")
        if "sha256" not in entry:
            raise OverlayError(f"{what} is missing mandatory sha256")
        digest = _parse_sha256(entry["sha256"], f"{what}.sha256")
        uid, gid = _entry_uid_gid(entry, what)
        parsed.append(OverlayFile(
            src=src, target=target, root=root_policy.root, mode=mode, uid=uid,
            gid=gid, label=short, selinux_context=context, size=size,
            sha256=digest,
        ))
    return parsed


def _validate_tree_conflicts(files: Sequence[OverlayFile], dirs: Sequence[OverlayDir]) -> None:
    kinds: dict[str, str] = {}
    for entry in [*files, *dirs]:
        kind = "file" if isinstance(entry, OverlayFile) else "dir"
        if entry.target in kinds:
            raise OverlayError(f"duplicate target in manifest: {entry.target}")
        kinds[entry.target] = kind
    for target, kind in kinds.items():
        parent = posixpath.dirname(target)
        while parent and parent != "/":
            if parent in kinds and kinds[parent] == "file":
                raise OverlayError(f"target {target} is nested below file target {parent}")
            parent = posixpath.dirname(parent)


def _parse_provenance(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise OverlayError("manifest provenance must be an object")
    allowed = {"source", "license", "redistributable", "commit", "url", "notes"}
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise OverlayError(f"manifest provenance has unknown fields: {', '.join(unknown)}")
    out: dict[str, Any] = {}
    for key in ("source", "license", "commit", "url"):
        if key in value:
            out[key] = _require_string(value[key], f"provenance.{key}")
    if "redistributable" in value:
        if not isinstance(value["redistributable"], bool):
            raise OverlayError("provenance.redistributable must be a boolean")
        out["redistributable"] = value["redistributable"]
    if "notes" in value:
        out["notes"] = _normalize_notes(value["notes"], "provenance.notes")
    return out


def parse_overlay_manifest(data: Any, policy: OverlayPolicy | None = None) -> OverlayManifest:
    """Validate a manifest JSON object (no filesystem access) and normalize it."""
    policy = policy or _default_policy()
    if not isinstance(data, Mapping):
        raise OverlayError("overlay manifest root must be a JSON object")
    allowed_top = {
        "schema_version", "name", "version", "kind", "provenance", "boot", "notes",
        "files", "dirs", "vendor_files", "data_files", "data_dirs",
    }
    unknown = sorted(set(data) - allowed_top)
    if unknown:
        raise OverlayError(f"manifest has unknown fields: {', '.join(unknown)}")
    if not _is_int(data.get("schema_version")) or data["schema_version"] != SCHEMA_VERSION:
        raise OverlayError(f"manifest schema_version must be {SCHEMA_VERSION}")
    name = _require_string(data.get("name", "custom-overlay"), "manifest.name")
    version = _require_string(data.get("version", "0"), "manifest.version")
    notes = _normalize_notes(data["notes"], "manifest.notes") if "notes" in data else []
    provenance = _parse_provenance(data.get("provenance"))
    boot = _validate_boot_block(data["boot"], "manifest.boot") if "boot" in data else {}
    top_kind = _require_token(data["kind"], "manifest.kind") if "kind" in data else None
    boot_kind = _require_token(boot["kind"], "manifest.boot.kind") if "kind" in boot else None
    if top_kind and boot_kind and top_kind != boot_kind:
        raise OverlayError("manifest.kind and manifest.boot.kind disagree")
    declared_kind = top_kind or boot_kind
    if policy.supported_kinds is not None:
        if declared_kind is None:
            supported = ", ".join(policy.supported_kinds)
            raise OverlayError(f"manifest must declare a kind supported by the profile ({supported})")
        if declared_kind not in policy.supported_kinds:
            supported = ", ".join(policy.supported_kinds)
            raise OverlayError(f"manifest kind {declared_kind!r} is not supported by the profile ({supported})")
    kind = declared_kind or "custom"

    if "files" in data and ("vendor_files" in data or "data_files" in data):
        raise OverlayError("manifest must not mix files with vendor_files/data_files")
    if "dirs" in data and "data_dirs" in data:
        raise OverlayError("manifest must not mix dirs with data_dirs")
    if "files" in data:
        raw_files: Any = data["files"]
    elif "vendor_files" in data or "data_files" in data:
        vf = data.get("vendor_files", [])
        df = data.get("data_files", [])
        if not isinstance(vf, (list, tuple)) or not isinstance(df, (list, tuple)):
            raise OverlayError("manifest vendor_files/data_files must be lists")
        raw_files = list(vf) + list(df)
    else:
        raise OverlayError("manifest is missing files")
    raw_dirs = data.get("dirs", data.get("data_dirs", []))
    files = _parse_manifest_files(raw_files, policy)
    dirs = _parse_manifest_dirs(raw_dirs, policy)
    if not files and not dirs:
        raise OverlayError("overlay manifest contains no files or directories")
    _validate_tree_conflicts(files, dirs)
    files = sorted(files, key=lambda item: item.target)
    dirs = sorted(dirs, key=lambda item: item.target)
    return OverlayManifest(
        schema_version=SCHEMA_VERSION,
        name=name,
        version=version,
        kind=kind,
        provenance=provenance,
        boot=boot,
        notes=tuple(notes),
        files=tuple(files),
        dirs=tuple(dirs),
    )


# ---------------------------------------------------------------------------
# Filesystem validation and deterministic digests


def resolve_overlay_paths(
    manifest: str | Path, overlay_root: str | Path | None = None
) -> tuple[Path, Path]:
    """Resolve ``--manifest`` (file or directory containing overlay.json) and root."""
    raw_manifest = Path(manifest).expanduser()
    if raw_manifest.is_dir():
        root = Path(overlay_root).expanduser() if overlay_root is not None else raw_manifest
        manifest_path = raw_manifest / "overlay.json"
        if not manifest_path.is_file():
            raise OverlayError(f"overlay manifest not found: {manifest_path}")
    else:
        manifest_path = raw_manifest
        root = Path(overlay_root).expanduser() if overlay_root is not None else manifest_path.parent
    if manifest_path.is_symlink():
        raise OverlayError(f"overlay manifest must not be a symlink: {manifest_path}")
    if not manifest_path.is_file():
        raise OverlayError(f"overlay manifest not found: {manifest_path}")
    if root.is_symlink():
        raise OverlayError(f"overlay root must not be a symlink: {root}")
    if not root.is_dir():
        raise OverlayError(f"overlay root not found: {root}")
    return manifest_path.resolve(), root.resolve()


def _open_verified_source(root: Path, entry: OverlayFile) -> bytes:
    """Read one overlay source without traversing symlinks and verify size/hash."""
    parts = entry.src.split("/")
    current = root
    for part in parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError as exc:
            raise OverlayError(f"overlay source missing for {entry.src}") from exc
        except OSError as exc:
            raise OverlayError(f"cannot inspect overlay source {entry.src}: {exc}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise OverlayError(f"overlay source uses a symlink: {entry.src}")
        if current != root / "/".join(parts) and not stat.S_ISDIR(st.st_mode):
            raise OverlayError(f"overlay source parent is not a directory: {entry.src}")
    if not stat.S_ISREG(st.st_mode):
        raise OverlayError(f"overlay source is not a regular file: {entry.src}")
    if st.st_size != entry.size:
        raise OverlayError(
            f"overlay source size mismatch for {entry.src}: got {st.st_size}, expected {entry.size}"
        )
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(current, flags)
    except OSError as exc:
        raise OverlayError(f"cannot open overlay source {entry.src}: {exc}") from exc
    chunks: list[bytes] = []
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise OverlayError(f"overlay source is not a regular file: {entry.src}")
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if len(data) != entry.size:
        raise OverlayError(
            f"overlay source size mismatch for {entry.src}: got {len(data)}, expected {entry.size}"
        )
    actual = sha256_bytes(data)
    if actual != entry.sha256:
        raise OverlayError(
            f"overlay source SHA-256 mismatch for {entry.src}: got {actual}, expected {entry.sha256}"
        )
    real = current.resolve()
    if not str(real).startswith(str(root) + os.sep) and real != root:
        raise OverlayError(f"overlay source escapes overlay root: {entry.src}")
    return data


def _verify_source(root: Path, entry: OverlayFile) -> str:
    data = _open_verified_source(root, entry)
    return sha256_bytes(data)


def _manifest_canonical(manifest: OverlayManifest) -> dict[str, Any]:
    return {
        "schema_version": manifest.schema_version,
        "name": manifest.name,
        "version": manifest.version,
        "kind": manifest.kind,
        "provenance": manifest.provenance,
        "boot": manifest.boot,
        "notes": list(manifest.notes),
        "files": [
            {
                "src": item.src, "target": item.target, "mode": item.mode,
                "uid": item.uid, "gid": item.gid, "label": item.label,
                "selinux_context": item.selinux_context, "size": item.size,
                "sha256": item.sha256,
            }
            for item in manifest.files
        ],
        "dirs": [
            {
                "target": item.target, "mode": item.mode, "uid": item.uid,
                "gid": item.gid, "label": item.label,
                "selinux_context": item.selinux_context,
            }
            for item in manifest.dirs
        ],
    }


def overlay_digest(manifest: OverlayManifest) -> str:
    """Deterministic SHA-256 of the normalized manifest (sorted entries)."""
    encoded = json.dumps(
        _manifest_canonical(manifest), sort_keys=True, separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def validate_overlay(
    manifest: str | Path,
    overlay_root: str | Path | None = None,
    *,
    policy: OverlayPolicy | None = None,
    profile_data: Any = None,
) -> ValidatedOverlay:
    """Load, schema-check and hash-verify a local overlay directory."""
    if policy is not None and profile_data is not None:
        raise OverlayError("pass policy or profile_data, not both")
    if policy is None:
        policy = policy_from_profile(profile_data)
    manifest_path, root = resolve_overlay_paths(manifest, overlay_root)
    try:
        raw = manifest_path.read_bytes()
    except OSError as exc:
        raise OverlayError(f"cannot read overlay manifest {manifest_path}: {exc}") from exc
    if len(raw) > MAX_MANIFEST_BYTES:
        raise OverlayError(f"overlay manifest is too large ({len(raw)} bytes)")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OverlayError(f"invalid overlay manifest JSON in {manifest_path}: {exc}") from exc
    parsed = parse_overlay_manifest(data, policy)
    for entry in parsed.files:
        _verify_source(root, entry)
    return ValidatedOverlay(
        manifest=parsed,
        policy=policy,
        manifest_path=manifest_path,
        overlay_root=root,
        manifest_sha256=sha256_bytes(raw),
        overlay_digest=overlay_digest(parsed),
    )


def validate_overlay_directory(
    directory: str | Path,
    *,
    manifest_name: str = "overlay.json",
    policy: OverlayPolicy | None = None,
    profile_data: Any = None,
) -> ValidatedOverlay:
    root = Path(directory).expanduser()
    return validate_overlay(
        root / manifest_name, root, policy=policy, profile_data=profile_data
    )


def _policy_summary(policy: OverlayPolicy) -> dict[str, Any]:
    def root_summary(root_policy: RootPolicy) -> dict[str, Any]:
        return {
            "dir": root_policy.root,
            "flat_only": root_policy.flat_only,
            "allow_dirs": root_policy.allow_dirs,
            "allowed_modes": sorted(root_policy.allowed_modes),
            "dir_modes": sorted(root_policy.allowed_dir_modes),
            "labels": dict(root_policy.allowed_labels),
            "forbidden_dests": sorted(root_policy.forbidden_targets),
            "preserve_files_sha256": dict(root_policy.preserved_sha256),
            "shell_tmp_prefix": root_policy.shell_tmp_prefix,
            "shell_tmp_label": root_policy.shell_tmp_label,
        }
    return {
        "allowed_roots": list(policy.allowed_roots),
        "supported_kinds": list(policy.supported_kinds) if policy.supported_kinds else None,
        "roots": {root: root_summary(policy.roots[root]) for root in sorted(policy.roots)},
    }


def overlay_report(validated: ValidatedOverlay, profile_data: Any = None) -> dict[str, Any]:
    """Return JSON-serialisable plan/build report fields for a validated overlay."""
    manifest = validated.manifest
    return {
        "schema_version": manifest.schema_version,
        "name": manifest.name,
        "version": manifest.version,
        "kind": manifest.kind,
        "manifest_sha256": validated.manifest_sha256,
        "overlay_digest": validated.overlay_digest,
        "license": manifest.provenance.get("license"),
        "redistributable": manifest.provenance.get("redistributable"),
        "provenance": copy.deepcopy(manifest.provenance),
        "notes": list(manifest.notes),
        "manifest_path": str(validated.manifest_path),
        "overlay_root": str(validated.overlay_root),
        "inputs": [
            {
                "src": item.src, "target": item.target, "sha256": item.sha256,
                "size": item.size, "mode": item.mode, "uid": item.uid,
                "gid": item.gid, "label": item.label,
                "selinux_context": item.selinux_context,
            }
            for item in manifest.files
        ],
        "dirs": [
            {
                "target": item.target, "mode": item.mode, "uid": item.uid,
                "gid": item.gid, "label": item.label,
                "selinux_context": item.selinux_context,
            }
            for item in manifest.dirs
        ],
        "counts": {
            "files": len(manifest.files),
            "dirs": len(manifest.dirs),
            "bytes": sum(item.size for item in manifest.files),
        },
        "boot": copy.deepcopy(manifest.boot),
        "hook": copy.deepcopy(validated.policy.boot) if validated.policy.boot is not None else None,
    }


def custom_os_plan_fields(
    profile_data: Any, validated: ValidatedOverlay | None = None
) -> dict[str, Any]:
    """Plan/build integration fields derived from profile ``custom_os`` data."""
    mapping = _coerce_profile_mapping(profile_data)
    normalized = (
        validate_custom_os_profile(mapping.get("custom_os"))
        if mapping is not None and mapping.get("custom_os") is not None else None
    )
    policy = policy_from_profile(mapping)
    fields: dict[str, Any] = {
        "configured": normalized is not None,
        "schema_version": SCHEMA_VERSION,
        "policy": _policy_summary(policy),
        "boot": copy.deepcopy(policy.boot) if policy.boot is not None else None,
    }
    if normalized is not None:
        fields["profile_custom_os"] = copy.deepcopy(normalized)
    if validated is not None:
        if validated.policy.raw_custom_os != policy.raw_custom_os:
            raise OverlayError("overlay policy and profile custom_os data disagree")
        fields["enabled"] = True
        fields["overlay"] = overlay_report(validated, mapping)
    else:
        fields["enabled"] = False
        fields["overlay"] = None
    return fields


# ---------------------------------------------------------------------------
# Staging into a host directory tree (copy only after all hashes/conflicts pass)


def _ensure_root_dir(path: Path) -> Path:
    if path.is_symlink():
        raise OverlayError(f"destination root must not be a symlink: {path}")
    if path.exists():
        if not path.is_dir():
            raise OverlayError(f"destination root is not a directory: {path}")
        return path
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise OverlayError(f"cannot create destination root directory: {path}")
    return path


def _check_dest_components(
    base: Path, parts: Sequence[str], *, leaf_kind: str,
    overwrite: bool, what: str,
) -> None:
    current = base
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise OverlayError(f"destination path traverses a symlink for {what}: {current}")
        if current.exists() and not current.is_dir():
            raise OverlayError(f"destination parent is not a directory for {what}: {current}")
    leaf = current / parts[-1]
    if leaf.is_symlink():
        raise OverlayError(f"destination target is a symlink for {what}: {leaf}")
    if leaf.exists():
        if leaf_kind == "file":
            if not leaf.is_file():
                raise OverlayError(f"destination file target is not a regular file for {what}: {leaf}")
            if not overwrite:
                raise OverlayError(f"destination file already exists for {what}: {leaf}")
        elif not leaf.is_dir():
            raise OverlayError(f"destination directory target is not a directory for {what}: {leaf}")


def _ensure_dest_dirs(base: Path, parts: Sequence[str]) -> None:
    current = base
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise OverlayError(f"destination path traverses a symlink: {current}")
        if not current.exists():
            try:
                current.mkdir(mode=0o755)
            except OSError as exc:
                raise OverlayError(f"cannot create directory {current}: {exc}") from exc
        if not current.is_dir():
            raise OverlayError(f"destination parent is not a directory: {current}")


def _apply_ownership(path: Path, uid: int, gid: int, *, apply: bool) -> tuple[bool, str | None]:
    if not apply:
        return False, None
    try:
        st = os.lstat(path)
        if st.st_uid == uid and st.st_gid == gid:
            return True, None
        os.chown(path, uid, gid)
        return True, None
    except (AttributeError, PermissionError, OSError) as exc:
        return False, type(exc).__name__


def _apply_safety_metadata(
    path: Path, mode: str, uid: int, gid: int, context: str,
    *, apply_ownership: bool, apply_security_labels: bool,
) -> dict[str, Any]:
    ownership_applied, ownership_error = _apply_ownership(path, uid, gid, apply=apply_ownership)
    try:
        os.chmod(path, int(mode, 8))
    except OSError as exc:
        raise OverlayError(f"cannot set mode on {path}: {exc}") from exc
    selinux_applied: bool | None = None
    selinux_error: str | None = None
    if apply_security_labels:
        try:
            if not hasattr(os, "setxattr"):
                raise OSError("setxattr unavailable")
            os.setxattr(path, "security.selinux", context.encode("utf-8") + b"\0")
            selinux_applied = True
        except OSError as exc:
            selinux_applied = False
            selinux_error = type(exc).__name__
    return {
        "ownership_applied": ownership_applied,
        "ownership_error": ownership_error,
        "selinux_applied": selinux_applied,
        "selinux_error": selinux_error,
    }


def _safe_existing_regular(base: Path, parts: Sequence[str], what: str) -> Path:
    current = base
    for index, part in enumerate(parts):
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError as exc:
            raise OverlayError(f"preserved file is missing for {what}: {current}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise OverlayError(f"preserved path traverses a symlink for {what}: {current}")
        if index < len(parts) - 1 and not stat.S_ISDIR(st.st_mode):
            raise OverlayError(f"preserved path parent is not a directory for {what}: {current}")
    if not stat.S_ISREG(os.lstat(current).st_mode):
        raise OverlayError(f"preserved path is not a regular file for {what}: {current}")
    return current


def verify_preserved_files(
    validated: ValidatedOverlay, destinations: Mapping[str, str | Path]
) -> list[dict[str, Any]]:
    """Verify policy-preserved stock files under the provided destination roots."""
    reports: list[dict[str, Any]] = []
    for root, root_policy in sorted(validated.policy.roots.items()):
        if not root_policy.preserved_sha256 or root not in destinations:
            continue
        base = Path(destinations[root]).expanduser()
        if not base.is_dir() or base.is_symlink():
            raise OverlayError(f"destination root for preserved files is not a directory: {base}")
        for rel, expected in sorted(root_policy.preserved_sha256.items()):
            target = f"{root}/{rel}"
            path = _safe_existing_regular(base, rel.split("/"), target)
            data = path.read_bytes()
            actual = sha256_bytes(data)
            if actual != expected:
                raise OverlayError(
                    f"preserved file hash mismatch for {target}: got {actual}, expected {expected}"
                )
            reports.append({
                "target": target, "path": str(path), "sha256": actual, "ok": True,
            })
    return reports


def _stage_destinations(
    policy: OverlayPolicy,
    destinations: Mapping[str, str | Path] | None,
    tree_root: str | Path | None,
) -> dict[str, Path]:
    result: dict[str, Path] = {}
    if tree_root is not None:
        base = Path(tree_root).expanduser()
        for root in policy.allowed_roots:
            result[root] = base / root.lstrip("/")
    for key, value in (destinations or {}).items():
        if not isinstance(key, str):
            raise OverlayError(f"destination root key must be a string: {key!r}")
        root = _normalize_abs_path(key, "destination root")
        if root not in policy.roots:
            raise OverlayError(f"unknown destination root: {root}")
        result[root] = Path(value).expanduser()
    if not result:
        raise OverlayError("no staging destinations provided (pass tree_root or destinations)")
    return result


def _root_part(root: str, target: str) -> str:
    return target[len(root) + 1:]


def stage_overlay(
    validated: ValidatedOverlay,
    destinations: Mapping[str, str | Path] | None = None,
    *,
    tree_root: str | Path | None = None,
    overwrite: bool = False,
    apply_ownership: bool = True,
    verify_preserved: bool = True,
    apply_security_labels: bool = False,
) -> dict[str, Any]:
    """Stage a validated overlay into host directories mapped from target roots.

    Every source is re-hashed and every destination conflict/symlink checked
    before any file is written.  Ownership is applied when host permissions
    allow it; SELinux labels are recorded and optionally set as xattrs.
    """
    root_map = _stage_destinations(validated.policy, destinations, tree_root)
    manifest = validated.manifest
    used_roots = sorted({item.root for item in (*manifest.files, *manifest.dirs)})
    missing = [root for root in used_roots if root not in root_map]
    if missing:
        raise OverlayError(f"missing staging destination for roots: {', '.join(missing)}")
    for root, path in root_map.items():
        if path.is_symlink():
            raise OverlayError(f"destination root must not be a symlink: {path}")
        if path.exists() and not path.is_dir():
            raise OverlayError(f"destination root is not a directory: {path}")

    # Preflight: verify all sources and destination conflicts before any writes.
    for entry in manifest.files:
        _verify_source(validated.overlay_root, entry)
    preserved_reports: list[dict[str, Any]] = []
    if verify_preserved:
        preserved_reports = verify_preserved_files(validated, root_map)
    dir_parts: dict[str, list[str]] = {}
    for entry in sorted(manifest.dirs, key=lambda d: d.target.count("/")):
        rel = _root_part(entry.root, entry.target)
        parts = rel.split("/")
        dir_parts[entry.target] = parts
        base = root_map[entry.root]
        if base.exists():
            _check_dest_components(base, parts, leaf_kind="dir", overwrite=False, what=entry.target)
    file_parts: dict[str, list[str]] = {}
    for entry in manifest.files:
        rel = _root_part(entry.root, entry.target)
        parts = rel.split("/")
        file_parts[entry.target] = parts
        base = root_map[entry.root]
        if base.exists():
            _check_dest_components(base, parts, leaf_kind="file", overwrite=overwrite, what=entry.target)

    # Stage directories and files.
    staged_dirs: list[dict[str, Any]] = []
    for entry in sorted(manifest.dirs, key=lambda d: d.target.count("/")):
        base = _ensure_root_dir(root_map[entry.root])
        parts = dir_parts[entry.target]
        _ensure_dest_dirs(base, parts[:-1])
        dest = base.joinpath(*parts)
        if dest.is_symlink():
            raise OverlayError(f"destination target became a symlink: {dest}")
        if not dest.exists():
            dest.mkdir(mode=0o755)
        meta = _apply_safety_metadata(
            dest, entry.mode, entry.uid, entry.gid, entry.selinux_context,
            apply_ownership=apply_ownership,
            apply_security_labels=apply_security_labels,
        )
        staged_dirs.append({
            "target": entry.target, "path": str(dest), "mode": entry.mode,
            "uid": entry.uid, "gid": entry.gid, "label": entry.label,
            "selinux_context": entry.selinux_context, **meta,
        })

    staged_files: list[dict[str, Any]] = []
    temp_names: list[str] = []
    for entry in manifest.files:
        base = _ensure_root_dir(root_map[entry.root])
        parts = file_parts[entry.target]
        _ensure_dest_dirs(base, parts[:-1])
        dest = base.joinpath(*parts)
        if dest.is_symlink():
            raise OverlayError(f"destination target became a symlink: {dest}")
        if dest.exists() and not overwrite:
            raise OverlayError(f"destination file appeared during staging: {dest}")
        data = _open_verified_source(validated.overlay_root, entry)
        if sha256_bytes(data) != entry.sha256:
            raise OverlayError(f"source changed during staging: {entry.src}")
        fd, tmp_name = tempfile.mkstemp(
            dir=str(dest.parent), prefix=".odji-overlay-", suffix=".tmp"
        )
        tmp_path = Path(tmp_name)
        temp_names.append(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            meta = _apply_safety_metadata(
                tmp_path, entry.mode, entry.uid, entry.gid, entry.selinux_context,
                apply_ownership=apply_ownership,
                apply_security_labels=apply_security_labels,
            )
            if overwrite:
                os.replace(tmp_path, dest)
            else:
                try:
                    os.link(tmp_path, dest)
                except FileExistsError as exc:
                    raise OverlayError(f"destination file already exists for {entry.target}: {dest}") from exc
                except OSError:
                    if dest.exists():
                        raise OverlayError(f"destination file already exists for {entry.target}: {dest}")
                    os.replace(tmp_path, dest)
                else:
                    os.unlink(tmp_path)
            temp_names.remove(tmp_name)
        finally:
            if tmp_name in temp_names:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                temp_names.remove(tmp_name)
        staged_files.append({
            "target": entry.target, "path": str(dest), "src": entry.src,
            "sha256": entry.sha256, "size": entry.size, "mode": entry.mode,
            "uid": entry.uid, "gid": entry.gid, "label": entry.label,
            "selinux_context": entry.selinux_context, **meta,
        })

    ownership_skipped = sum(
        1 for item in (*staged_dirs, *staged_files) if not item["ownership_applied"]
    )
    warnings: list[str] = []
    if apply_ownership and ownership_skipped:
        warnings.append(
            f"ownership metadata not applied for {ownership_skipped} entries "
            "(host permissions do not allow chown); modes/hashes/labels recorded"
        )
    if apply_security_labels:
        selinux_skipped = [
            item for item in (*staged_dirs, *staged_files)
            if item["selinux_applied"] is False
        ]
        if selinux_skipped:
            warnings.append(
                f"security.selinux xattr not applied for {len(selinux_skipped)} entries "
                "(host filesystem does not allow it); labels recorded in report"
            )
    return {
        "ok": True,
        "manifest_sha256": validated.manifest_sha256,
        "overlay_digest": validated.overlay_digest,
        "destinations": {root: str(path) for root, path in sorted(root_map.items())},
        "staged_files": len(staged_files),
        "staged_dirs": len(staged_dirs),
        "files": staged_files,
        "dirs": staged_dirs,
        "preserved": preserved_reports,
        "warnings": warnings,
        "checks": {
            "all_hashes_verified": True,
            "sources_reverified": True,
            "preserved_files_unchanged": True if verify_preserved else None,
            "symlink_traversal_rejected": True,
        },
    }


def load_overlay(
    manifest: str | Path,
    overlay_root: str | Path | None = None,
    policy: OverlayPolicy | None = None,
    *,
    profile_data: Any = None,
) -> ValidatedOverlay:
    """Compatibility/convenience alias for :func:`validate_overlay`."""
    return validate_overlay(
        manifest, overlay_root, policy=policy, profile_data=profile_data
    )


def apply_overlay_to_tree(
    manifest_or_validated: ValidatedOverlay | str | Path,
    stage_root: str | Path,
    *,
    overlay_root: str | Path | None = None,
    policy: OverlayPolicy | None = None,
    profile_data: Any = None,
    destinations: Mapping[str, str | Path] | None = None,
    overwrite: bool = False,
    apply_ownership: bool = True,
    verify_preserved: bool = True,
    apply_security_labels: bool = False,
) -> dict[str, Any]:
    """Validate (if needed) and stage an overlay into ``stage_root``."""
    if isinstance(manifest_or_validated, ValidatedOverlay):
        validated = manifest_or_validated
    else:
        validated = validate_overlay(
            manifest_or_validated, overlay_root, policy=policy, profile_data=profile_data
        )
    return stage_overlay(
        validated,
        destinations,
        tree_root=stage_root,
        overwrite=overwrite,
        apply_ownership=apply_ownership,
        verify_preserved=verify_preserved,
        apply_security_labels=apply_security_labels,
    )


# ---------------------------------------------------------------------------
# Optional host-only ext4 copy helper (works on a copy; never touches devices)


def _tool_path(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise OverlayError(f"required host tool not found on PATH: {name}")
    return path


def _debugfs_run(
    debugfs: str, image: Path, args: Sequence[str], *, cwd: Path | None = None,
    text: bool = True,
) -> subprocess.CompletedProcess:
    result = subprocess.run(
        [debugfs, *args, str(image)],
        capture_output=True, text=text, cwd=str(cwd) if cwd else None,
    )
    return result


def _debugfs_stat(debugfs: str, image: Path, path: str) -> str | None:
    result = _debugfs_run(debugfs, image, ["-R", f"stat {path}"])
    output = (result.stdout or "") + (result.stderr or "")
    if "File not found" in output or "not found by ext2_lookup" in output:
        return None
    if "Inode:" in output:
        return output
    raise OverlayError(f"debugfs stat failed for {path}: {output.strip()}")


def _debugfs_cat(debugfs: str, image: Path, path: str) -> bytes:
    result = _debugfs_run(debugfs, image, ["-R", f"cat {path}"], text=False)
    combined = result.stdout + result.stderr
    if result.returncode != 0 or b"File not found" in combined or b"not found by ext2_lookup" in combined:
        raise OverlayError(f"debugfs cat failed for {path}: {combined.decode(errors='replace')[:400]}")
    return result.stdout


def _image_dir_exists(debugfs: str, image: Path, path: str) -> bool:
    if path == "/":
        return True
    st = _debugfs_stat(debugfs, image, path)
    if st is None:
        return False
    if "Type: directory" not in st:
        raise OverlayError(f"image path is not a directory: {path}")
    return True


def _image_file_type(debugfs: str, image: Path, path: str) -> str | None:
    st = _debugfs_stat(debugfs, image, path)
    if st is None:
        return None
    for kind in ("regular", "directory", "symlink"):
        if f"Type: {kind}" in st:
            return kind
    return "other"


def bake_overlay_into_ext4_copy(
    validated: ValidatedOverlay,
    source_image: str | Path,
    dest_image: str | Path,
    *,
    target_prefixes: Mapping[str, str],
    only_roots: Sequence[str] | None = None,
    overwrite: bool = False,
    debugfs: str = "debugfs",
    e2fsck: str | None = "e2fsck",
) -> dict[str, Any]:
    """Bake a validated overlay into a *copy* of an ext4 image using debugfs.

    ``target_prefixes`` maps logical roots (e.g. ``/vendor``, ``/data``) to
    in-image directories.  A prefix of ``/`` maps targets directly to the
    image root (a dedicated vendor partition).  When ``only_roots`` is given,
    only entries below those roots are baked into this image copy (useful for
    split-partition layouts).  The source image is never modified; work happens
    on a temporary copy next to ``dest_image`` which is renamed only after
    debugfs and e2fsck verification succeed.
    """
    debugfs_bin = _tool_path(debugfs)
    e2fsck_bin = _tool_path(e2fsck) if e2fsck else None
    source = Path(source_image).expanduser()
    dest = Path(dest_image).expanduser()
    if source.is_symlink() or not source.is_file():
        raise OverlayError(f"source image must be a regular file: {source}")
    if dest.is_symlink():
        raise OverlayError(f"destination image must not be a symlink: {dest}")
    if source.resolve() == dest.resolve():
        raise OverlayError("destination image must be a copy, not the source image")
    if dest.exists() and not overwrite:
        raise OverlayError(f"destination image already exists (pass overwrite=True): {dest}")

    prefixes: dict[str, str] = {}
    for key, raw_prefix in target_prefixes.items():
        root = _normalize_abs_path(key, "target prefixes key")
        if root not in validated.policy.roots:
            raise OverlayError(f"unknown target prefixes root: {root}")
        prefix = _normalize_abs_path(raw_prefix, f"target prefix for {root}", allow_root=True)
        if prefix != "/" and _under_forbidden(prefix):
            raise OverlayError(f"target prefix must not be under a forbidden root: {prefix}")
        prefixes[root] = prefix
    manifest = validated.manifest
    used_roots = sorted({item.root for item in (*manifest.files, *manifest.dirs)})
    if only_roots is not None:
        if isinstance(only_roots, (str, bytes)) or not isinstance(only_roots, Sequence) or not only_roots:
            raise OverlayError("only_roots must be a non-empty sequence of target roots")
        selected: list[str] = []
        for raw_root in only_roots:
            root = _normalize_abs_path(raw_root, "only_roots")
            if root not in validated.policy.roots:
                raise OverlayError(f"unknown only_roots entry: {root}")
            if root in selected:
                raise OverlayError(f"duplicate only_roots entry: {root}")
            selected.append(root)
        missing = [root for root in selected if root not in prefixes]
        if missing:
            raise OverlayError(f"missing target prefix for only_roots: {', '.join(missing)}")
        selected_set = set(selected)
        active_roots = sorted(selected_set)
        target_files = [item for item in manifest.files if item.root in selected_set]
        target_dirs = [item for item in manifest.dirs if item.root in selected_set]
    else:
        missing = [root for root in used_roots if root not in prefixes]
        if missing:
            raise OverlayError(f"missing target prefix for roots: {', '.join(missing)}")
        active_roots = used_roots
        target_files = list(manifest.files)
        target_dirs = list(manifest.dirs)

    def image_path(target: str) -> str:
        matches = [root for root in validated.policy.roots if _is_within(target, root)]
        if not matches:
            raise OverlayError(f"target has no configured root: {target}")
        root = max(matches, key=len)
        rel = target[len(root) + 1:]
        prefix = prefixes[root]
        return "/" + rel if prefix == "/" else f"{prefix}/{rel}"

    # Stage into a temp directory (validates hashes/copies, no symlink traversal).
    source_sha_before = sha256_file(source)
    temp_parent = dest.parent if dest.parent.exists() else None
    if temp_parent is None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        temp_parent = dest.parent
    with tempfile.TemporaryDirectory(prefix="odji-overlay-bake-") as tmp_name:
        tmp_dir = Path(tmp_name)
        stage_dests = {
            root: tmp_dir / root.lstrip("/")
            for root in used_roots
        }
        stage_report = stage_overlay(
            validated, stage_dests, overwrite=False, apply_ownership=False,
            verify_preserved=False, apply_security_labels=False,
        )
        staged_by_target = {item["target"]: item for item in stage_report["files"]}
        # Copy source to a temporary image beside dest.
        fd, work_name = tempfile.mkstemp(dir=str(temp_parent), prefix=".odji-overlay-img-")
        os.close(fd)
        work_image = Path(work_name)
        shutil.copyfile(source, work_image)
        try:
            # Require mapped root prefixes to exist as directories in the image;
            # create missing parent directories below them as needed.
            for root in active_roots:
                if prefixes[root] != "/" and not _image_dir_exists(debugfs_bin, work_image, prefixes[root]):
                    raise OverlayError(
                        f"target prefix directory {prefixes[root]} not found in source image"
                    )
            wanted_dirs: set[str] = set()
            for entry in target_dirs:
                wanted_dirs.add(image_path(entry.target))
            for entry in target_files:
                parent = posixpath.dirname(image_path(entry.target))
                while parent and parent != "/":
                    wanted_dirs.add(parent)
                    parent = posixpath.dirname(parent)
            existing_dirs: set[str] = {"/"}
            for path in sorted(wanted_dirs, key=lambda p: p.count("/")):
                st = _debugfs_stat(debugfs_bin, work_image, path)
                if st is not None:
                    if "Type: directory" not in st:
                        raise OverlayError(f"image path exists and is not a directory: {path}")
                    existing_dirs.add(path)
                else:
                    parent = posixpath.dirname(path)
                    if parent not in existing_dirs:
                        raise OverlayError(f"image parent directory missing for {path}")
                    result = _debugfs_run(
                        debugfs_bin, work_image, ["-w", "-R", f"mkdir {path}"],
                    )
                    combined = (result.stdout or "") + (result.stderr or "")
                    if "already exists" in combined or "error" in combined.lower() or "not found" in combined.lower():
                        raise OverlayError(f"debugfs mkdir failed for {path}: {combined.strip()}")
                    existing_dirs.add(path)

            commands: list[str] = []
            for index, entry in enumerate(target_dirs):
                ipath = image_path(entry.target)
                commands.append(f"sif {ipath} mode 0{0o40000 | int(entry.mode, 8):o}")
                commands.append(f"sif {ipath} uid {entry.uid}")
                commands.append(f"sif {ipath} gid {entry.gid}")
                val_name = f"sel_dir_{index:05d}"
                (tmp_dir / val_name).write_bytes(entry.selinux_context.encode() + b"\0")
                commands.append(f"ea_set -f {val_name} {ipath} security.selinux")
            for index, entry in enumerate(target_files):
                ipath = image_path(entry.target)
                existing = _image_file_type(debugfs_bin, work_image, ipath)
                if existing is not None:
                    if not overwrite:
                        raise OverlayError(f"image target already exists: {ipath}")
                    if existing != "regular":
                        raise OverlayError(f"image target exists and is not a regular file: {ipath}")
                    commands.append(f"rm {ipath}")
                staged = staged_by_target[entry.target]
                staged_path = Path(staged["path"])
                # Copy staged file to a space-free relative name in temp dir.
                host_name = f"file_{index:05d}"
                shutil.copyfile(staged_path, tmp_dir / host_name)
                commands.append(f"write {host_name} {ipath}")
                commands.append(f"sif {ipath} mode 0{0o100000 | int(entry.mode, 8):o}")
                commands.append(f"sif {ipath} uid {entry.uid}")
                commands.append(f"sif {ipath} gid {entry.gid}")
                val_name = f"sel_file_{index:05d}"
                (tmp_dir / val_name).write_bytes(entry.selinux_context.encode() + b"\0")
                commands.append(f"ea_set -f {val_name} {ipath} security.selinux")
            # Verify preserved stock file hashes inside the image before/after.
            preserved_checks = []
            for root, rp in sorted(validated.policy.roots.items()):
                if not rp.preserved_sha256 or root not in prefixes:
                    continue
                for rel, expected in sorted(rp.preserved_sha256.items()):
                    target = f"{root}/{rel}"
                    ipath = image_path(target)
                    before = sha256_bytes(_debugfs_cat(debugfs_bin, work_image, ipath))
                    if before != expected:
                        raise OverlayError(
                            f"preserved image file hash mismatch for {target}: got {before}, expected {expected}"
                        )
                    preserved_checks.append({"target": target, "image_path": ipath, "sha256": before})
            if commands:
                cmd_file = tmp_dir / "commands.txt"
                cmd_file.write_text("\n".join(commands) + "\n", encoding="utf-8")
                result = _debugfs_run(
                    debugfs_bin, work_image, ["-w", "-f", str(cmd_file)], cwd=tmp_dir,
                )
                combined = (result.stdout or "") + (result.stderr or "")
                bad_lines = [
                    line for line in combined.splitlines()
                    if line.strip() and not line.startswith("debugfs ")
                    and "Allocated inode" not in line
                ]
                if result.returncode != 0 or any(
                    any(marker in line.lower() for marker in (
                        "file not found", "already exists", "error", "while creating",
                        "invalid", "no such", "usage",
                    ))
                    for line in bad_lines
                ):
                    raise OverlayError(
                        "debugfs overlay replay failed: " + "; ".join(bad_lines[:10])
                    )
            # Readback checks: hashes, metadata and labels.
            for entry in target_files:
                ipath = image_path(entry.target)
                data = _debugfs_cat(debugfs_bin, work_image, ipath)
                if sha256_bytes(data) != entry.sha256:
                    raise OverlayError(f"image readback hash mismatch for {ipath}")
                st = _debugfs_stat(debugfs_bin, work_image, ipath) or ""
                owner_match = re.search(r"User:\s+(\d+)\s+Group:\s+(\d+)", st)
                mode_match = re.search(r"Mode:\s+([0-7]+)", st)
                if not owner_match or (int(owner_match.group(1)), int(owner_match.group(2))) != (entry.uid, entry.gid):
                    raise OverlayError(f"image owner readback mismatch for {ipath}")
                if not mode_match or int(mode_match.group(1), 8) != int(entry.mode, 8):
                    raise OverlayError(f"image mode readback mismatch for {ipath}")
                ea = _debugfs_run(debugfs_bin, work_image, ["-R", f"ea_get -x {ipath} security.selinux"])
                hex_out = (ea.stdout or "").replace("\n", " ")
                expected_hex = (entry.selinux_context.encode() + b"\0").hex()
                if expected_hex not in hex_out.replace(" ", ""):
                    raise OverlayError(f"image SELinux label readback mismatch for {ipath}")
            for check in preserved_checks:
                after = sha256_bytes(_debugfs_cat(debugfs_bin, work_image, check["image_path"]))
                if after != check["sha256"]:
                    raise OverlayError(f"preserved image file changed: {check['target']}")
            if e2fsck_bin:
                result = subprocess.run(
                    [e2fsck_bin, "-fn", str(work_image)], capture_output=True, text=True,
                )
                if result.returncode != 0:
                    raise OverlayError(
                        f"e2fsck failed on baked image copy: {result.stdout[-1000:]}{result.stderr[-1000:]}"
                    )
            if sha256_file(source) != source_sha_before:
                raise OverlayError("source image changed during copy bake")
            work_sha = sha256_file(work_image)
            if dest.exists():
                if not overwrite:
                    raise OverlayError(f"destination image appeared: {dest}")
                os.replace(work_image, dest)
            else:
                try:
                    os.link(work_image, dest)
                except FileExistsError as exc:
                    raise OverlayError(f"destination image already exists: {dest}") from exc
                else:
                    os.unlink(work_image)
            return {
                "ok": True,
                "source_image": str(source),
                "source_sha256": source_sha_before,
                "dest_image": str(dest),
                "dest_sha256": work_sha,
                "dest_bytes": dest.stat().st_size,
                "target_prefixes": prefixes,
                "baked_roots": active_roots,
                "manifest_sha256": validated.manifest_sha256,
                "overlay_digest": validated.overlay_digest,
                "staged_files": len(target_files),
                "staged_dirs": len(target_dirs),
                "image_paths": {
                    "files": [
                        {"target": entry.target, "image_path": image_path(entry.target)}
                        for entry in target_files
                    ],
                    "dirs": [
                        {"target": entry.target, "image_path": image_path(entry.target)}
                        for entry in target_dirs
                    ],
                },
                "preserved": preserved_checks,
                "checks": {
                    "source_unchanged": True,
                    "e2fsck_ok": True if e2fsck_bin else None,
                    "debugfs_readback_ok": True,
                    "preserved_files_unchanged": True,
                    "metadata_and_labels_ok": True,
                    "device_access": False,
                },
            }
        finally:
            if work_image.exists():
                work_image.unlink()
