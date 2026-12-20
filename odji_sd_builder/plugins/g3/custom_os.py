# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
"""Generic, optional custom-OS handoff hook resolution for the G3 SD OS build.

The hook is opt-in: a default G3 build keeps the stock-UI/TinkerGlass handoff
unchanged even when the profile declares a ``custom_os`` policy block.  Passing
``--option custom_os_hook=1``, ``--option custom_os=...`` or ``--overlay ...``
enables a generic init service that uses the stock ``dji_glasses`` binary only
as a carrier into the ``dji_services`` SELinux domain, preloads a clean-room
preload built by Zig, and executes a data/vendor-side handoff script.  Any
missing/invalid prerequisite fails closed and leaves the armed stock UI alone.

No vendor-OS names, binaries or host paths are embedded in generated init
files; the optional profile ``custom_os.boot`` block overrides the generic
defaults below.
"""

from __future__ import annotations

import copy
import json
import re

G3_CUSTOM_OS_MARKER_ENV = "G3_CUSTOM_OS"
G3_CUSTOM_OS_SCRIPT_ENV = "G3_CUSTOM_OS_SCRIPT"

G3_CUSTOM_OS_HOOK_DEFAULTS = {
    "service": "g3_custom_os",
    "carrier": "/system/bin/dji_glasses",
    "preload": "/vendor/g3_custom_os.so",
    "script": "/data/g3/custom_os_handoff.sh",
    "trigger": "sd_os_handoff",
}

G3_FORBIDDEN_VENDOR_NAMES = ("tinkerglass", "raven")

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
    for name in G3_FORBIDDEN_VENDOR_NAMES:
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


def _validate_custom_os_hook(config: object) -> dict:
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
            return None  # type: ignore[return-value]
        if not isinstance(boot, dict):
            raise ValueError("custom_os.boot must be a mapping")
        source = boot
    else:
        source = config
    if "schema_version" in source:
        if source["schema_version"] != 1:
            raise ValueError("custom_os hook schema_version must be 1")
    allowed_keys = set(_HOOK_KEYS) | {"handoff_trigger", "trigger", "gates", "schema_version"}
    unknown = sorted(set(source) - allowed_keys)
    if unknown:
        raise ValueError(f"custom_os hook has unknown fields: {', '.join(unknown)}")
    if "trigger" in source and "handoff_trigger" in source:
        if source["trigger"] != source["handoff_trigger"]:
            raise ValueError("custom_os hook trigger and handoff_trigger disagree")
    hook: dict = {}
    for key in _HOOK_KEYS:
        if key == "trigger":
            raw = source.get("handoff_trigger", source.get("trigger", G3_CUSTOM_OS_HOOK_DEFAULTS[key]))
        else:
            raw = source.get(key, G3_CUSTOM_OS_HOOK_DEFAULTS[key])
        if not isinstance(raw, str) or not raw:
            raise ValueError(f"custom_os hook {key} must be a non-empty string")
        if _has_control(raw) or len(raw) > 512:
            raise ValueError(f"custom_os hook {key} is invalid: {raw!r}")
        _check_no_vendor_names(raw, key)
        hook[key] = raw
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,31}", hook["service"]):
        raise ValueError(f"invalid custom_os hook service name: {hook['service']!r}")
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,31}", hook["trigger"]):
        raise ValueError(f"invalid custom_os hook trigger: {hook['trigger']!r}")
    if hook["carrier"] != "/system/bin/dji_glasses":
        raise ValueError("custom_os hook carrier must be /system/bin/dji_glasses")
    if not re.fullmatch(r"/vendor/[A-Za-z0-9._-]+\.so", hook["preload"]):
        raise ValueError(f"invalid custom_os hook preload path: {hook['preload']!r}")
    script = hook["script"]
    if (
        not re.fullmatch(r"/(?:data|vendor)/[A-Za-z0-9._/-]+\.sh", script)
        or ".." in script
        or "//" in script
    ):
        raise ValueError(f"invalid custom_os hook script path: {script!r}")
    if "gates" in source and source["gates"] is not None:
        hook["gates"] = _validate_gates(source["gates"])
    return hook


def resolve_custom_os_hook(custom_os: bool | str | dict | None) -> dict | None:
    """Resolve an optional generic custom-OS handoff config, failing closed.

    ``None``/``False`` keeps the stock-UI-only init profile.  ``True`` enables
    the generic default paths.  A mapping may use the profile ``custom_os`` /
    ``custom_os.boot`` fields (``service``, ``carrier``, ``preload``,
    ``script``, ``handoff_trigger``, ``gates``); invalid or vendor-specific
    values raise ``ValueError``.
    """
    if custom_os is None or custom_os is False:
        return None
    if custom_os is True:
        return dict(G3_CUSTOM_OS_HOOK_DEFAULTS)
    if isinstance(custom_os, str):
        low = custom_os.strip().lower()
        if low in _BOOL_FALSE:
            return None
        if low in _BOOL_TRUE:
            return dict(G3_CUSTOM_OS_HOOK_DEFAULTS)
        raise ValueError(f"invalid custom_os hook option value: {custom_os!r}")
    if not isinstance(custom_os, dict):
        raise ValueError("custom_os hook config must be a mapping or bool")
    if not custom_os:
        return dict(G3_CUSTOM_OS_HOOK_DEFAULTS)
    if "boot" in custom_os:
        boot = custom_os["boot"]
        if boot is None or boot is False:
            return None
        if not isinstance(boot, dict):
            raise ValueError("custom_os.boot must be a mapping")
        return _validate_custom_os_hook(custom_os)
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
        return resolved if resolved is not None else dict(G3_CUSTOM_OS_HOOK_DEFAULTS)
    if not isinstance(boot, dict):
        raise ValueError("profile custom_os.boot must be a mapping")
    return _validate_custom_os_hook(custom_os)


def _is_path_like(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in _BOOL_FALSE and value.strip().lower() not in _BOOL_TRUE
    return False


def _classify_enable_value(value: object, key: str) -> tuple[str, dict | None, str | None]:
    """Return (state, direct_config, path_text) for a custom_os/overlay option."""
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
    *,
    auto_enable_from_profile: bool = False,
) -> dict | None:
    """Read build options for the optional G3 generic custom-OS handoff hook.

    Canonical option: ``--option custom_os_hook=1`` (or 0 to disable).  Passing
    ``custom_os``/``overlay`` (a local overlay path or bool) also enables the
    hook.  G3 keeps the hook disabled unless explicitly requested; when enabled,
    a profile ``custom_os.boot`` block supplies defaults for service, carrier,
    preload, script and trigger.  Conflicting explicit values fail closed.
    """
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
            return _profile_hook(profile_data) or dict(G3_CUSTOM_OS_HOOK_DEFAULTS)
        if isinstance(value, str):
            low = value.strip().lower()
            if low in _BOOL_FALSE:
                return None
            if low in _BOOL_TRUE:
                return _profile_hook(profile_data) or dict(G3_CUSTOM_OS_HOOK_DEFAULTS)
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
        return _profile_hook(profile_data) or dict(G3_CUSTOM_OS_HOOK_DEFAULTS)
    if explicit:
        return None
    if auto_enable_from_profile and profile_data is not None and profile_data.get("custom_os") is not None:
        return _profile_hook(profile_data)
    return None


def custom_os_hook_manifest_fields(
    hook: dict,
    *,
    preload_output: str,
    preload_sha256: str,
) -> dict:
    """Build manifest fields describing the compiled generic handoff hook."""
    validated = _validate_custom_os_hook(hook)
    assert validated is not None
    if not preload_output or "/" in preload_output or preload_output != validated["preload"].rsplit("/", 1)[1]:
        raise ValueError("preload output name does not match hook preload path")
    if not re.fullmatch(r"[0-9a-f]{64}", preload_sha256):
        raise ValueError("preload_sha256 must be a lowercase 64-hex SHA-256")
    fields = {
        "service": validated["service"],
        "carrier": validated["carrier"],
        "preload": validated["preload"],
        "preload_output": preload_output,
        "preload_mode": "0644",
        "preload_sha256": preload_sha256,
        "script": validated["script"],
        "trigger": validated["trigger"],
        "marker_env": f"{G3_CUSTOM_OS_MARKER_ENV}=1",
        "script_env": f"{G3_CUSTOM_OS_SCRIPT_ENV}={validated['script']}",
        "stock_ui_fallback": "on boot sets dji.glasses_service=1 before the handoff trigger",
    }
    if "gates" in validated:
        fields["gates"] = copy.deepcopy(validated["gates"])
    return fields
