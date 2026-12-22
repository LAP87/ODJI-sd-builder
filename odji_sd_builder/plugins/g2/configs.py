"""Goggles 2 (e3t_zv900, build 19109) hook policy and dual-volume config generators.

Original clean-room MIT implementation. All functions validate and transform
user-supplied stock G2 files fail-closed; no DJI binaries or stock contents are
embedded here.
"""

from __future__ import annotations

import copy
import json
import re


G2_FORBIDDEN_VENDOR_NAMES = ("tinkerglass", "raven")

CUSTOM_OS_HOOK_DEFAULTS = {
    "service": "g2_custom_os",
    "carrier": "/system/bin/dji_glasses",
    "preload": "/vendor/g2_custom_os.so",
    "script": "/data/g2/custom_os_handoff.sh",
    "trigger": "sd_os_handoff",
}
CUSTOM_OS_SCRIPT_ENV = "G2_CUSTOM_OS_SCRIPT"
ODJI_MENU_PRELOAD = "/vendor/g2_odji_menu.so"
ODJI_MENU_ENV = "G2_ODJI_MENU"

_HOOK_KEYS = ("service", "carrier", "preload", "script", "trigger")
_BOOL_FALSE = {"", "0", "false", "no", "off", "none"}
_BOOL_TRUE = {"1", "true", "yes", "on"}
_PROFILE_KEYS = {
    "schema_version", "supported_kinds", "allowed_roots", "vendor", "data",
    "boot", "notes",
}


def _has_control(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _check_no_vendor_names(value: object, label: str) -> None:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    lowered = text.lower()
    for name in G2_FORBIDDEN_VENDOR_NAMES:
        if name in lowered:
            raise ValueError(f"custom_os hook {label} must not contain vendor-OS names: {value!r}")


def _validate_gates(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("custom_os hook gates must be an object")
    try:
        copied = copy.deepcopy(value)
        encoded = json.dumps(copied, sort_keys=True, default=str)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"custom_os hook gates must be JSON-serializable: {exc}") from exc
    if len(encoded) > 65536:
        raise ValueError("custom_os hook gates is too large")
    _check_no_vendor_names(copied, "gates")
    return copied


def _validate_custom_os_hook(config: object) -> dict | None:
    if not isinstance(config, dict):
        raise ValueError("custom_os hook config must be a mapping")
    if "boot" in config:
        unknown_top = sorted(set(config) - _PROFILE_KEYS - {"boot"})
        if unknown_top:
            raise ValueError(f"custom_os hook profile has unknown fields: {', '.join(unknown_top)}")
        if "schema_version" in config and config["schema_version"] != 1:
            raise ValueError("custom_os hook schema_version must be 1")
        boot = config["boot"]
        if boot is None or boot is False:
            return None
        if not isinstance(boot, dict):
            raise ValueError("custom_os.boot must be a mapping")
        source = boot
    else:
        source = config
    if "schema_version" in source and source["schema_version"] != 1:
        raise ValueError("custom_os hook schema_version must be 1")
    allowed_keys = set(_HOOK_KEYS) | {"handoff_trigger", "trigger", "gates", "schema_version"}
    unknown = sorted(set(source) - allowed_keys)
    if unknown:
        raise ValueError(f"custom_os hook has unknown fields: {', '.join(unknown)}")
    if "trigger" in source and "handoff_trigger" in source:
        if source["trigger"] != source["handoff_trigger"]:
            raise ValueError("custom_os hook trigger and handoff_trigger disagree")
    allowed: dict = {}
    for key in _HOOK_KEYS:
        if key == "trigger":
            value = source.get("handoff_trigger", source.get("trigger", CUSTOM_OS_HOOK_DEFAULTS[key]))
        else:
            value = source.get(key, CUSTOM_OS_HOOK_DEFAULTS[key])
        if not isinstance(value, str) or not value:
            raise ValueError(f"custom_os hook {key} must be a non-empty string")
        if _has_control(value) or len(value) > 512:
            raise ValueError(f"custom_os hook {key} is invalid: {value!r}")
        _check_no_vendor_names(value, key)
        allowed[key] = value
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,31}", allowed["service"]):
        raise ValueError(f"invalid custom_os hook service name: {allowed['service']!r}")
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,31}", allowed["trigger"]):
        raise ValueError(f"invalid custom_os hook trigger: {allowed['trigger']!r}")
    if allowed["carrier"] != "/system/bin/dji_glasses":
        raise ValueError("custom_os hook carrier must be /system/bin/dji_glasses")
    if not re.fullmatch(r"/vendor/[A-Za-z0-9._-]+\.so", allowed["preload"]):
        raise ValueError(f"invalid custom_os hook preload path: {allowed['preload']!r}")
    script = allowed["script"]
    if (
        not re.fullmatch(r"/(?:data|vendor)/[A-Za-z0-9._/-]+\.sh", script)
        or ".." in script
        or "//" in script
    ):
        raise ValueError(f"invalid custom_os hook script path: {script!r}")
    if "gates" in source and source["gates"] is not None:
        allowed["gates"] = _validate_gates(source["gates"])
    return allowed


def resolve_custom_os_hook(custom_os: bool | str | dict | None) -> dict | None:
    """Resolve an optional generic G2 custom-OS handoff config, failing closed."""
    if custom_os is None or custom_os is False:
        return None
    if custom_os is True:
        return dict(CUSTOM_OS_HOOK_DEFAULTS)
    if isinstance(custom_os, str):
        low = custom_os.strip().lower()
        if low in _BOOL_FALSE:
            return None
        if low in _BOOL_TRUE:
            return dict(CUSTOM_OS_HOOK_DEFAULTS)
        raise ValueError(f"invalid custom_os hook option value: {custom_os!r}")
    if not isinstance(custom_os, dict):
        raise ValueError("custom_os hook config must be a mapping or bool")
    if not custom_os:
        return dict(CUSTOM_OS_HOOK_DEFAULTS)
    return _validate_custom_os_hook(custom_os)


def _profile_hook(profile_data: dict | None) -> dict | None:
    if not isinstance(profile_data, dict):
        return None
    custom_os = profile_data.get("custom_os")
    if custom_os is None:
        return None
    if not isinstance(custom_os, dict):
        raise ValueError("profile custom_os must be a mapping")
    boot = custom_os.get("boot")
    if boot is None:
        resolved = resolve_custom_os_hook(custom_os)
        return resolved if resolved is not None else dict(CUSTOM_OS_HOOK_DEFAULTS)
    if not isinstance(boot, dict):
        raise ValueError("profile custom_os.boot must be a mapping")
    return _validate_custom_os_hook(custom_os)


def _classify_enable_value(value: object, key: str) -> tuple[str, dict | None, str | None]:
    if value is None or value is False:
        return "disabled", None, None
    if value is True:
        return "enabled", None, None
    if isinstance(value, str):
        low = value.strip().lower()
        if low in _BOOL_FALSE:
            return "disabled", None, None
        if low in _BOOL_TRUE:
            return "enabled", None, None
        if _has_control(value) or not value.strip():
            raise ValueError(f"{key} option must not be empty or contain control characters")
        return "enabled", None, value
    if isinstance(value, dict):
        if not value:
            return "enabled", None, None
        resolved = resolve_custom_os_hook(value)
        if resolved is None:
            return "disabled", None, None
        return "enabled", resolved, None
    raise ValueError(f"{key} option must be a path, bool or mapping")


def resolve_custom_os_options(
    options: dict,
    profile_data: dict | None = None,
) -> dict | None:
    """Resolve G2 custom_os_hook / custom_os / overlay options, failing closed."""
    if not isinstance(options, dict):
        raise ValueError("build options must be a mapping")
    explicit = any(key in options for key in ("custom_os_hook", "custom_os", "overlay"))
    if "custom_os_hook" in options:
        value = options["custom_os_hook"]
        if value is None or value is False:
            return None
        if isinstance(value, bool):
            if not value:
                return None
            return _profile_hook(profile_data) or dict(CUSTOM_OS_HOOK_DEFAULTS)
        if isinstance(value, str):
            low = value.strip().lower()
            if low in _BOOL_FALSE:
                return None
            if low in _BOOL_TRUE:
                return _profile_hook(profile_data) or dict(CUSTOM_OS_HOOK_DEFAULTS)
            raise ValueError(f"invalid custom_os_hook option value: {value!r}")
        raise ValueError("custom_os_hook option must be a boolean or string")

    enabled = False
    disabled = False
    direct_config: dict | None = None
    paths: list[str] = []
    for key in ("custom_os", "overlay"):
        if key not in options:
            continue
        state, direct, path_text = _classify_enable_value(options[key], key)
        if state == "disabled":
            disabled = True
            continue
        enabled = True
        if direct is not None:
            if direct_config is not None and direct_config != direct:
                raise ValueError("conflicting custom_os/overlay hook mappings")
            direct_config = direct
        if path_text is not None:
            paths.append(path_text)
    if enabled and disabled:
        raise ValueError("conflicting custom_os/overlay options (both enabled and disabled)")
    if paths and len(set(paths)) > 1:
        raise ValueError(f"conflicting overlay paths in options: {sorted(set(paths))!r}")
    if direct_config is not None and paths:
        raise ValueError("conflicting custom_os mapping and overlay path options")
    if enabled:
        if direct_config is not None:
            return direct_config
        return _profile_hook(profile_data) or dict(CUSTOM_OS_HOOK_DEFAULTS)
    if explicit:
        return None
    return None


def generate_dvr_storage_json(stock_media_storage_bytes: bytes) -> bytes:
    """Validate G2 stock media_storage_conf.json and emit dual-volume SD-OS mapping.

    Stock G2 declares both ``STORAGE_MGR_DEV_TYPE_EMMC`` (``/mnt/media_rw/emulated``)
    and ``STORAGE_MGR_DEV_TYPE_SDCARD0`` (``/mnt/media_rw/sdcard0``). On SD-OS,
    internal eMMC is disabled in the DTB, so both entries are kept explicitly
    mapped onto SD-backed volumes without targeting internal eMMC while keeping
    ``master_device``, ``vold_client_id``, and ``visibility`` intact.
    """
    try:
        parsed = json.loads(stock_media_storage_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid G2 media_storage_conf.json: {exc}") from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("storage_dev_list"), list):
        raise ValueError("G2 media_storage_conf.json must contain storage_dev_list")
    devs = parsed["storage_dev_list"]
    by_type = {}
    for entry in devs:
        if not isinstance(entry, dict) or "storage_type" not in entry:
            raise ValueError("malformed storage_dev_list entry in G2 media_storage_conf.json")
        by_type[entry["storage_type"]] = entry
    required = ("STORAGE_MGR_DEV_TYPE_EMMC", "STORAGE_MGR_DEV_TYPE_SDCARD0")
    missing = [k for k in required if k not in by_type]
    if missing:
        raise ValueError(f"G2 media_storage_conf.json missing expected entries: {', '.join(missing)}")

    emmc_entry = copy.deepcopy(by_type["STORAGE_MGR_DEV_TYPE_EMMC"])
    sd_entry = copy.deepcopy(by_type["STORAGE_MGR_DEV_TYPE_SDCARD0"])
    if emmc_entry.get("root") != "/mnt/media_rw/emulated":
        raise ValueError("unexpected G2 InternalStorage/emulated root path")
    if sd_entry.get("root") != "/mnt/media_rw/sdcard0":
        raise ValueError("unexpected G2 SD_Card/sdcard0 root path")

    # Preserve both volume slots while mapping both cleanly on SD-OS:
    # sdcard0 stays visible (master SD-backed volume); emulated stays hidden
    # and resolves through the SD alias (/dev/block/by-name/media -> G2VIDEO).
    emmc_entry["check_speed"] = False
    emmc_entry["visibility"] = False
    sd_entry["visibility"] = True
    out = {
        "master_device": parsed.get("master_device", "STORAGE_MGR_DEV_INDEX_INTERNAL"),
        "storage_dev_list": [emmc_entry, sd_entry],
    }
    return (json.dumps(out, indent=4) + "\n").encode("utf-8")


def generate_sd_vold_fstab(stock_fstab_bytes: bytes) -> bytes:
    """Validate G2 vendor/etc/fstab.e3t and emit an SD-safe dual-volume vold.fstab.

    Refuses to emit any entry referencing ``mmcblk0`` (internal eMMC). Requires
    both stock G2 voldmanaged declarations (``emulated/InternalStorage`` and
    ``sdcard0/SD_Card``) to be present in the supplied stock fstab.
    """
    text = stock_fstab_bytes.decode("utf-8", errors="strict")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    has_emulated = any(
        "voldmanaged=emulated:auto,fs_label=InternalStorage,no_exportpc" in ln
        and ln.startswith("/dev/block/by-name/media")
        for ln in lines
    )
    has_sdcard0 = any(
        "voldmanaged=sdcard0:auto,noemulatedsd,fs_label=SD_Card" in ln
        and "f9304000.dwsd0" in ln
        for ln in lines
    )
    if not has_emulated or not has_sdcard0:
        raise ValueError(
            "G2 fstab.e3t lacks required emulated/InternalStorage and sdcard0/SD_Card entries"
        )
    rendered = "\n".join([
        "# G2 SD-OS vold fstab (dual-volume mapping; internal eMMC is disabled)",
        "# /dev/block/by-name/media is symlinked by early-init to the SD G2VIDEO partition.",
        "/dev/block/by-name/media\tauto\tauto\tdefaults\tvoldmanaged=emulated:auto,fs_label=InternalStorage,no_exportpc",
        "/mnt/media_rw/sdcard0\tauto\tauto\tdefaults\tvoldmanaged=sdcard0:auto,noemulatedsd,fs_label=SD_Card",
        "",
    ])
    if "mmcblk0" in rendered:
        raise ValueError("generated G2 vold.fstab must not reference internal eMMC mmcblk0")
    return rendered.encode("utf-8")
