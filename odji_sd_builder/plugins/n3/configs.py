"""N3 (build 29024) SD init/config generation from user-supplied stock files.

Adapted from ODJI N3 SD-OS research and the N3-adapted earlynerd/second-sight
(MIT) builder. Copyright (c) 2026 Second Sight contributors; see
plugins/n3/NOTICE.md. No stock files or binaries are embedded here: every
function consumes bytes loaded and hash-verified from the user's own stock
artifacts, and all build pins come from the loaded profile JSON.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from ...core.artifacts import replace_once, sha256_bytes


N3_MODULE_OPTIONS = {
    "vc_encoder_pm_jpeg": "enable_auto_suspend=1 platform=e3t",
    "codec_h265e_e3t": "enable_auto_suspend=1",
    "codec_cdma_e3t": "enable_auto_suspend=1",
    "codec_r2t_e3t": "enable_auto_suspend=1",
    "codec_h264e_e3t": "enable_auto_suspend=1",
    "vc_decoder": "platform=e3t",
}

N3_BASE_SERVICE_FILES = (
    "logd.rc", "servicemanager.rc", "dji_glasses.rc", "dji_media_server.rc",
    "dji_system.rc", "dji_media_player.rc", "dji_arhome.rc",
)
N3_INTEGRATION_SERVICE_SOURCES = {
    "dji_audio.rc": {"dji_audio"},
    "dji_blackbox.rc": {"dji_blackbox_v2"},
    "dji_charger.rc": {"dji_charger"},
    "tombstoned.rc": {"tombstoned"},
    "android.hardware.configstore@1.1-service.rc": {"vendor.configstore-hal"},
    "dji_agent.rc": {"dji_agent"},
    "dji_amt.rc": {"dji_amt"},
    "dji_upgrade.rc": {"dji_upgrade"},
    "dji_ftpd.rc": {"dji_ftpd"},
    "vold.rc": {"vold"},
    "init.log.rc": {"kernel_log", "system_log", "upgrade_log", "vold_log"},
    "init.e3t.rc": {"sys_perf_log", "watchdogd"},
}
N3_ROOT_SERVICES = {
    "dji_config_store", "dji_network", "dji_sw_uav", "dji_wlm", "dji_gfsk_agent",
    "netd", "coredump_monitor", "dji_sdrs_agent", "console",
    "dji_lte", "dji_fcdump", "dji_nn_server",
}
N3_PRODUCT_PROPERTIES = {
    "dji.config_store", "dji.blackbox_service_v2", "dji.system_service",
    "dji.glasses_service", "dji.media_player", "dji.media_server", "dji.audio_service",
    "dji.wlm_service", "dji.lte_service", "dji.gfsk_agent_service",
    "dji.upgrade_service", "dji.agent_service", "dji.amt_service",
    "dji.ftpd_service", "dji.fcdump_service", "dji.sdrs_agent_service",
    "dji.charger_service", "dji.arhome_service", "mount.blackbox",
}
N3_EXCLUDED_SERVICES = {
    "dji_sec", "upgrade_test", "init_part", "start_dji_system",
    "setup_usb", "dji_hms", "dbus", "logtagd", "lmkd", "wait_for_keymaster",
}
N3_EXCLUDED_PROPERTIES = {"dji.sec_service"}
N3_EXCLUDED_INIT_FILES = {
    "dbus.rc": "not started by N3 product_config (hbl.dbus_service unset)",
    "dji_hms.rc": "not started by N3 product_config (dji.hms_service unset)",
    "dji_sec.rc": "excluded: dji_sec reports gls not activated and blocks stock UI on SD boot; not needed for SN/version",
    "djiconfigstore.rc": "duplicate dji_config_store definition; init.rc copy selected",
    "init.e3t.usb.rc": "N3 hand-rolled USB/ADB profile generated in sdsvc.x (no stock serial literal)",
    "lmkd.rc": "all content commented out in stock N3",
    "logtagd.rc": "writes /data/misc/logd/event-log-tags on every boot; excluded",
    "netd.rc": "duplicate netd definition; init.rc copy selected",
    "upgrade_test.rc": "upgrade_test writer excluded; no /cache/upgrade_test trigger",
    "wait_for_keymaster.rc": "no keymaster/encryption service on N3 SD OS",
}
N3_NOTES = {
    "init.rc": "root services/actions; OMC/acct/camfreq/sysctls/cgroup2/pstore/GNSS actions ported; symlink actions moved to staged root aliases",
    "init.e3t.rc": "includes sys_perf_log and watchdogd services only; omits init_part, start_dji_system, mount_all, auto_analysis copies",
    "init.log.rc": "N3 adds vold_log; all four log services included and started",
    "logd.rc": "logd + logd-reinit services included; on fs event-log-tags write omitted",
    "dji_blackbox.rc": "dji_blackbox_v2 only; stock v1 dji_blackbox service omitted",
}

N3_FORBIDDEN_VENDOR_NAMES = ("tinkerglass", "raven")

# Generic custom-OS handoff contract. The optional hook uses the stock
# dji_glasses binary only as a carrier into the stock dji_services domain (the
# same known-good transition used by external launchers) and loads a tiny MIT
# preload which execs a data-side script. No custom-OS names live in sdsvc.x.
CUSTOM_OS_HOOK_DEFAULTS = {
    "service": "n3_custom_os",
    "carrier": "/system/bin/dji_glasses",
    "preload": "/vendor/n3_custom_os.so",
    "script": "/data/n3/custom_os_handoff.sh",
    "trigger": "sd_os_handoff",
}
CUSTOM_OS_SCRIPT_ENV = "N3_CUSTOM_OS_SCRIPT"
ODJI_MENU_PRELOAD = "/vendor/n3_odji_menu.so"
ODJI_MENU_ENV = "N3_ODJI_MENU"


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
    for name in N3_FORBIDDEN_VENDOR_NAMES:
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
    """Resolve an optional generic custom-OS handoff config, failing closed.

    ``None``/``False`` keeps the default stock-UI-only init profile. ``True``
    enables the default generic paths. A mapping may use the profile
    ``custom_os`` / ``custom_os.boot`` fields (``service``, ``carrier``,
    ``preload``, ``script``, ``handoff_trigger``, ``gates``); invalid or
    vendor-specific values raise.
    """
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
        return resolved if resolved is not None else dict(CUSTOM_OS_HOOK_DEFAULTS)
    if not isinstance(boot, dict):
        raise ValueError("profile custom_os.boot must be a mapping")
    return _validate_custom_os_hook(custom_os)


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
    """Read the optional build option for the generic custom-OS handoff hook.

    Canonical option: ``--option custom_os_hook=1`` (or 0 to disable). Passing
    ``custom_os``/``overlay`` (a local overlay path or bool) also enables the
    hook. N3 keeps the hook disabled unless explicitly requested; when enabled,
    a profile ``custom_os.boot`` block supplies defaults for service, carrier,
    preload, script and trigger. Conflicting explicit values fail closed.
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
    if auto_enable_from_profile and profile_data is not None and profile_data.get("custom_os") is not None:
        return _profile_hook(profile_data)
    return None


def _usb_detach_actions() -> list[str]:
    """Unbind UDC and clear existing configfs function links before relinking."""
    actions = ['write /sys/kernel/config/usb_gadget/g1/UDC ""']
    actions += [
        f"rm /sys/kernel/config/usb_gadget/g1/configs/c.1/f{index}"
        for index in range(1, 9)
    ]
    return actions


def _usb_prepare_actions(include_adb: bool) -> list[str]:
    """Start FunctionFS services and wait for descriptors/UDC before linking."""
    actions = []
    if include_adb:
        actions += ["start adbd", "wait /dev/usb-ffs/adb/ep2 5"]
    actions += [
        "start usb_bulk_raw",
        "start usb_bulk_raw_04",
        "start usb_bulk_raw_05",
        "start usb_bulk_raw_06",
        "start usb_bulk_raw_01",
        "wait /dev/usb-ffs/bulk/ep2 5",
        "wait /dev/usb-ffs/bulk4/ep2 5",
        "wait /dev/usb-ffs/bulk5/ep2 5",
        "wait /dev/usb-ffs/bulk6/ep2 5",
        "wait /dev/usb-ffs/bulk1/ep2 5",
    ]
    actions.append("wait /sys/class/udc/f9100000.usb 5")
    return actions


def _usb_function_actions(name: str, links: tuple[tuple[int, str], ...], maxpacket: bool) -> list[str]:
    actions = [
        f'write /sys/kernel/config/usb_gadget/g1/configs/c.1/strings/0x409/configuration "{name}"',
    ]
    if maxpacket:
        actions.append('write /sys/kernel/config/usb_gadget/g1/functions/ffs.bulk4/maxpacket "65536"')
    for index, function in links:
        actions.append(
            f"symlink /sys/kernel/config/usb_gadget/g1/functions/{function} "
            f"/sys/kernel/config/usb_gadget/g1/configs/c.1/f{index}"
        )
    actions += [
        'write /sys/kernel/config/usb_gadget/g1/UDC "f9100000.usb"',
        "setprop sys.usb.state ${sys.usb.config}",
    ]
    return actions

def read_sections(data: bytes) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    header = None
    for raw in data.decode("utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not raw[0].isspace():
            header = line
            if header in sections:
                raise ValueError(f"duplicate init section {header!r}")
            sections[header] = []
        else:
            if header is None:
                raise ValueError(f"indented line outside section: {raw!r}")
            sections[header].append(line)
    return sections


def service_sections(src: bytes, names: set[str]) -> dict[str, list[str]]:
    selected = {}
    for header, actions in read_sections(src).items():
        if header.startswith("service ") and header.split()[1] in names:
            selected[header] = actions
        elif header.startswith("on property:") and actions:
            words = actions[0].split()
            if len(words) == 2 and words[0] in {"start", "stop"} and words[1] in names:
                selected[header] = actions
    found = {h.split()[1] for h in selected if h.startswith("service ")}
    if found != names:
        raise ValueError(f"missing stock service definitions: {sorted(names - found)}")
    return selected


def stock_actions(rc: dict[str, list[str]], event: str, *prefixes: str) -> list[str]:
    actions = [line for line in rc[event] if line.startswith(prefixes)]
    for p in prefixes:
        if not any(line.startswith(p) for line in actions):
            raise ValueError(f"missing expected N3 stock action in {event}: {p!r}")
    return actions



def generate_sdsvc(
    stock: dict,
    profile_data: dict,
    custom_os: bool | str | dict | None = None,
    odji_menu: bool = False,
) -> bytes:
    custom_os_hook = resolve_custom_os_hook(custom_os)
    pins = profile_data["stock_hashes"]
    boot_modules = list(profile_data["boot_modules"])
    rc = read_sections(stock["init.rc"])
    devtmpfs = read_sections(stock["init.devtmpfs.rc"])
    environ = read_sections(stock["init.environ.rc"])
    board_init = read_sections(stock["system_init"]["init.e3t.rc"])
    product_sh = stock["product_config.sh"].decode("utf-8")

    # Product config: verify the N3 service properties occur in stock product_config.sh
    # in the stock normal-boot order. dji_amt/dji_upgrade are required for SN and version info;
    # dji_sec is excluded because it reports gls not activated and blocks the stock UI on SD boot.
    normal_block = product_sh.split("bootmode == '1'", 1)[1].split("else", 1)[1].split("gui_log_dump.sh", 1)[0]
    expected_order = []
    for line in normal_block.splitlines():
        words = line.split()
        if len(words) == 3 and words[0] == "setprop" and words[1] in N3_PRODUCT_PROPERTIES and words[2] == "1":
            if words[1] not in expected_order:
                expected_order.append(words[1])
        # The always-on properties are set before the bootmode branch:
    pre_block = product_sh.split("if [ $bootmode == '1' ]", 1)[0]
    pre_order = []
    for line in pre_block.splitlines():
        words = line.split()
        if len(words) == 3 and words[0] == "setprop" and words[1] in N3_PRODUCT_PROPERTIES and words[2] == "1":
            if words[1] not in pre_order:
                pre_order.append(words[1])
    prop_order = pre_order + expected_order
    if set(prop_order) != N3_PRODUCT_PROPERTIES:
        raise ValueError(f"unexpected N3 product property sequence: missing={sorted(N3_PRODUCT_PROPERTIES - set(prop_order))}")
    for prop in ("dji.sec_service", "dji.upgrade_service", "dji.amt_service"):
        if f"setprop {prop} 1" not in product_sh:
            raise ValueError(f"expected N3 stock product property {prop} in product_config.sh")
    if "setprop dji.network_service 0" not in product_sh:
        raise ValueError("expected N3 dji.network_service 0 in product_config.sh")
    for prop in ("coredump_monitor.enable", "ro.vendor.gnsschip", "ro.vendor.wcn.gpschip=marlin3lite"):
        if prop not in product_sh:
            raise ValueError(f"expected {prop} in N3 product_config.sh")

    # early-init: N3 devtmpfs lines + selected N3 init.rc early-init actions + N3 extras.
    early = list(devtmpfs["on early-init"])
    early += stock_actions(
        rc, "on early-init",
        "write /proc/1/oom_score_adj ", "setrlimit nofile ",
        "mkdir /dev/memcg", "mount cgroup none /dev/memcg ",
        "mount tmpfs tmpfs /tmp ",
        "write /proc/sys/net/unix/max_dgram_qlen ", "start logd",
    )
    early += [
        "write /sys/bus/platform/drivers/omc-v1/f8046000.omc/start 1",
        "write /sys/bus/platform/drivers/omc-v1/f8046000.omc/time_interval 100",
        "write /dev/kmsg \"<3>enable omc\"",
        "mount cgroup none /acct nodev noexec nosuid cpuacct",
        "mkdir /acct/uid",
        "setrlimit 4 -1 -1",
        "symlink /sys/devices/platform/soc/soc:cam_clk_domain/camfreq /dev/camfreq",
        "ifup lo",
        "hostname localhost",
        "domainname localdomain",
        "chmod 01777 /tmp",
        "restorecon /tmp",
        "start ueventd",
        "write /dev/.pre_mount_early_done 1",
        "start dji_sdrs_agent",
    ]

    # on init: include N3 init.rc selected actions and N3 extra sysfs/cgroup/pstore/mnt views.
    init_actions = [
        "mount debugfs /sys/kernel/debug /sys/kernel/debug mode=755",
    ]
    init_actions += [line for line in environ["on init"] if len(line.split()) == 3]
    init_actions += [
        "wait /dev/watchdog 3",
        "start watchdogd",
    ]
    init_actions += stock_actions(
        rc, "on init",
        "sysclktz ", "mkdir /dev/cpuctl", "mount cgroup none /dev/cpuctl ",
        "mkdir /dev/cpuset", "mount cpuset none /dev/cpuset ",
        "copy /dev/cpuset/", "symlink /proc/self/fd ",
    )
    # N3 init.rc on init: sysctls, cgroup ownership/modes, cgroup2, fscklogs, pstore, exports.
    wanted_on_init_prefixes = [
        "write /proc/sys/kernel/panic_on_oops ", "write /proc/cpu/alignment ",
        "write /proc/sys/kernel/sched_tunable_scaling ", "write /proc/sys/kernel/sched_latency_ns ",
        "write /proc/sys/kernel/sched_wakeup_granularity_ns ", "write /proc/sys/kernel/randomize_va_space ",
        "write /proc/sys/vm/mmap_min_addr ", "write /proc/sys/net/ipv4/ping_group_range ",
        "write /proc/sys/kernel/sched_rt_runtime_us ", "write /proc/sys/kernel/sched_rt_period_us ",
        "write /proc/sys/net/core/rmem_max", "write /proc/sys/net/core/wmem_max",
        "write /proc/sys/net/ipv4/fwmark_reflect ", "write /proc/sys/net/ipv4/tcp_fwmark_accept ",
        "write /proc/sys/net/ipv4/conf/all/accept_redirects ", "chmod 0400 /proc/net/fib_trie",
        "chown system system /dev/cpuctl", "chmod 0666 /dev/cpuctl/tasks",
        "write /dev/cpuctl/cpu.rt_period_us ", "write /dev/cpuctl/cpu.rt_runtime_us ",
        "chown system system /dev/cpuset", "chmod 0664 /dev/cpuset/", "chmod 0775 /dev/cpuset/system-background",
        "mkdir /dev/cg2_bpf", "mount cgroup2 cg2_bpf /dev/cg2_bpf ",
        "chown root root /dev/cg2_bpf", "chmod 0600 /dev/cg2_bpf",
        "mkdir /dev/fscklogs ",
        "mount pstore pstore /sys/fs/pstore ", "chown system log /sys/fs/pstore/",
        "chmod 0440 /sys/fs/pstore/",
        "export DOWNLOAD_CACHE ", "setrlimit nice ",
        "mount configfs none /config ", "mkdir /mnt/runtime",
        "restorecon_recursive /mnt",
    ]
    # Keep only lines present in the stock on init block; key lines are asserted.
    present = []
    for line in rc["on init"]:
        if line.startswith(tuple(wanted_on_init_prefixes)):
            try:
                idx = present.index(line)
            except ValueError:
                present.append(line)
    for required in ("mount configfs none /config ", "mkdir /mnt/runtime ", "mkdir /dev/cg2_bpf",
                     "mount pstore pstore /sys/fs/pstore", "export DOWNLOAD_CACHE "):
        if not any(l.startswith(required) for l in present):
            raise ValueError(f"missing required N3 on init line prefix {required!r}")
    init_actions += present
    init_actions += [
        "trigger n3-adb-prepare",
        "chmod 0666 /dev/ion",
        "mkdir /mnt/media_rw 0750 root media_rw",
        "symlink /mnt/media_rw/emulated /mnt/media_rw/sdcard0",
        "restorecon /mnt/media_rw/sdcard0",
        "restorecon /system/etc/media_storage_conf.json",
    ]

    cfg: dict[str, list[str]] = {
        "on early-init": early,
        "on init": init_actions,
        "on late-init": list(rc["on late-init"]),
        "on late-fs": [
            "write /dev/.pre_mount_late_done 1",
            "write /proc/sys/vm/extra_free_kbytes 61440",
            "write /proc/sys/vm/min_free_kbytes 12288",
            "setprop ro.crypto.fuse_sdcard false",
            "chmod 0755 /sys/kernel/debug/tracing",
        ],
        "on post-fs": stock_actions(
            rc, "on post-fs",
            "load_system_props", "start logd", "start servicemanager",
            "chown system cache /cache", "chmod 0770 /cache", "restorecon_recursive /cache",
            "chown root log /proc/vmallocinfo", "chmod 0440 /proc/vmallocinfo",
            "chown root log /proc/slabinfo", "chmod 0440 /proc/slabinfo",
            "chown root system /proc/kmsg", "chmod 0440 /proc/kmsg",
            "chown root system /proc/sysrq-trigger", "chmod 0220 /proc/sysrq-trigger",
            "chmod 0444 /sys/fs/selinux/policy",
        ),
        "on post-fs-data": [
            "restorecon_recursive /data",
            "restorecon_recursive /factory_data",
            "restorecon_recursive /cali",
            "restorecon_recursive /blackbox",
            "chown system system /data",
            "chmod 0771 /data",
            "restorecon /data",
            "mkdir /dev/block/by-name 0755 root root",
            "symlink /dev/block/dm-0 /dev/block/by-name/factory_raw",
            "symlink /dev/block/dm-1 /dev/block/by-name/cali_raw1",
            "restorecon /dev/block/by-name/factory_raw",
            "restorecon /dev/block/by-name/cali_raw1",
            "start vold",
            "mkdir /data/misc 01771 system misc",
            "mkdir /data/tombstones 0771 system system",
            "mkdir /data/anr 0775 system system",
            # N3 GNSS/unicore directories and ownership (avoid recursive restorecon on SD)
            "mkdir /data/vendor 0777 system system",
            "mkdir /data/vendor/gnss 0777 system system",
            "mkdir /data/vendor/gnss/bin 0777 system system",
            "mkdir /data/vendor/gnss/supl 0777 system system",
            "mkdir /data/vendor/gnss/config 0777 system system",
            "mkdir /data/vendor/gnss/lte 0777 system system",
            "chown system system /data/vendor/gnss/bin/gnssmodem.bin",
            "chown system system /data/vendor/gnss/config/config.xml",
            "chown system system /data/vendor/gnss/supl/supl.xml",
            "chown system system /data/vendor/gnss/supl/spirentroot.cer",
            "chown system system /data/vendor/gnss/lte/ext.eph",
            "chown system system /data/vendor/gnss/lte/jpleph.405",
            "chown system system /data/vendor/gnss/lte/raw.obs",
            "chown system system /data/vendor/gnss/gnss.log",
            "chown system system /data/vendor/gnss/nmea.log",
            "chown system system /data/vendor/gnss/FlashCfg.cg",
            "chmod 666 /data/vendor/gnss/bin/gnssmodem.bin",
            "chmod 666 /data/vendor/gnss/config/config.xml",
            "chmod 660 /data/vendor/gnss/supl/supl.xml",
            "chmod 660 /data/vendor/gnss/supl/spirentroot.cer",
            "chmod 666 /data/vendor/gnss/lte/ext.eph",
            "chmod 666 /data/vendor/gnss/lte/jpleph.405",
            "chmod 660 /data/vendor/gnss/lte/raw.obs",
            "chmod 666 /data/vendor/gnss/gnss.log",
            "chmod 666 /data/vendor/gnss/nmea.log",
            "chmod 666 /data/vendor/gnss/FlashCfg.cg",
            "mkdir /data/vendor/unicore 0771 gps root",
            "chmod 0755 /proc/tty/driver",
            "chown gps root /dev/ttyS4",
            "chmod 0660 /dev/ttyS4",
            "mkdir /blackbox/camera 0700 root root",
            "mkdir /blackbox/camera/log 0700 root root",
            "mkdir /blackbox/upgrade 0755 root root",
            "mkdir /data/media 0770 media_rw media_rw",
            "restorecon /data/media",
            "mkdir /data/property 0700 root root",
            "mkdir /blackbox/system 0773 root log",
            "restorecon_recursive /blackbox/system",
            "mkdir /blackbox/system/coredump 0770 root log",
            "start tombstoned",
            "start console",
        ],
        "on load_persist_props_action": list(rc["on load_persist_props_action"]),
        "on firmware_mounts_complete": list(rc["on firmware_mounts_complete"]),
    }

    # on boot
    boot = [
        "setprop coredump_monitor.enable 1",
        "setprop ro.vendor.gnsschip marlin3lite",
        "setprop ro.vendor.wcn.gpschip marlin3lite",
        "start vendor.configstore-hal",
        "start netd",
        "start usb_bulk_raw",
        "start usb_bulk_raw_04",
        "start usb_bulk_raw_05",
        "start usb_bulk_raw_06",
        "start usb_bulk_raw_01",
    ]
    boot += [
        f"insmod /system/lib/modules/{name}.ko {N3_MODULE_OPTIONS.get(name, '')}".rstrip()
        for name in boot_modules
    ]
    boot += [
        "wait /dev/hantrodec 3",
        "start kernel_log",
        "start upgrade_log",
        "start system_log",
        "start vold_log",
        "wait /dev/teepriv0 3",
        "start tee-supplicant",
    ]
    for prop in prop_order:
        boot.append(f"setprop {prop} 1")
        if prop == "dji.config_store":
            boot.append("start dji_config_store")
        elif prop == "dji.blackbox_service_v2":
            boot.append("start dji_blackbox_v2")
    # N3 init.rc on boot: GNSS sysfs, sysctls, power permissions
    boot += [
        "chown system system /sys/class/misc/gnss_common_ctl/gnss_power_enable",
        "chown system system /sys/class/misc/gnss_common_ctl/gnss_dump",
        "chown system system /sys/class/misc/gnss_common_ctl/gnss_subsys",
        "chown system system /dev/gnss_pmnotify_ctl",
        "chmod 220 /sys/class/misc/gnss_common_ctl/gnss_power_enable",
        "chmod 660 /sys/class/misc/gnss_common_ctl/gnss_dump",
        "chmod 660 /sys/class/misc/gnss_common_ctl/gnss_subsys",
        "chmod 660 /dev/gnss_pmnotify_ctl",
        "write /proc/sys/net/core/xfrm_acq_expires 3600",
        "write /proc/sys/vm/overcommit_memory 1",
        "chown root system /sys/module/lowmemorykiller/parameters/adj",
        "chmod 0664 /sys/module/lowmemorykiller/parameters/adj",
        "chown root system /sys/module/lowmemorykiller/parameters/minfree",
        "chmod 0664 /sys/module/lowmemorykiller/parameters/minfree",
        "write /proc/sys/vm/dirty_expire_centisecs 500",
        "write /proc/sys/vm/dirty_writeback_centisecs 500",
        "write /proc/sys/vm/dirty_background_ratio 5",
        "chown system system /sys/power/autosleep",
        "chown system system /sys/power/state",
        "chown system system /sys/power/wakeup_count",
        "chown radio wakelock /sys/power/wake_lock",
        "chown radio wakelock /sys/power/wake_unlock",
        "chmod 0660 /sys/power/state",
        "chmod 0660 /sys/power/wake_lock",
        "chmod 0660 /sys/power/wake_unlock",
        "start sys_perf_log",
        f"trigger {custom_os_hook['trigger'] if custom_os_hook else 'sd_os_handoff'}",
    ]
    cfg["on boot"] = boot

    # Base stock services
    services: dict[str, list[str]] = {}
    for name in N3_BASE_SERVICE_FILES:
        src = stock["system_init"][name].replace(b"\r\n", b"\n")
        if name == "logd.rc":
            src = src.split(b"\non fs\n", 1)[0]
        secs = read_sections(src)
        services.update(secs)
    for h in (
        "service dji_dsp /system/bin/ss_dsp_manager",
        "on property:dji.dsp_service=1",
        "on property:dji.dsp_service=0",
    ):
        services[h] = rc[h]
    for h, acts in services.items():
        if h.startswith("service servicemanager "):
            acts = [l for l in acts if l != "critical" and not l.startswith("onrestart ")]
        cfg[h] = acts

    # Core SD OS services
    cfg["service ueventd /sbin/ueventd"] = ["user root", "seclabel u:r:ueventd:s0", "disabled", "oneshot"]
    cfg["service tee-supplicant /system/bin/tee-supplicant"] = [
        "user root", "group root", "seclabel u:r:dji_services:s0", "disabled",
    ]
    cfg["service adbd /system/bin/adbd --root_seclabel=u:r:su:s0"] = [
        "class core", "seclabel u:r:adbd:s0", "disabled",
    ]
    for svc_name, svc_arg in (
        ("usb_bulk_raw", ""), ("usb_bulk_raw_04", " 4"), ("usb_bulk_raw_05", " 5"),
        ("usb_bulk_raw_06", " 6"), ("usb_bulk_raw_01", " 1"),
    ):
        cfg[f"service {svc_name} /system/bin/usb_bulk_raw{svc_arg}"] = [
            "class core", "seclabel u:r:dji_services:s0", "disabled",
        ]

    # N3 USB/ADB profile (configfs g1, UDC f9100000.usb, VID/PID 2ca3:0020, product Goggles_N3)
    cfg["on n3-adb-prepare"] = [
        "mount configfs none /sys/kernel/config",
        "mkdir /dev/usb-ffs 0755 root root",
        "mkdir /dev/usb-ffs/adb 0770 shell shell",
        "mkdir /dev/usb-ffs/bulk 0770 root root",
        "mkdir /dev/usb-ffs/bulk4 0770 root root",
        "mkdir /dev/usb-ffs/bulk5 0770 root root",
        "mkdir /dev/usb-ffs/bulk6 0770 root root",
        "mkdir /dev/usb-ffs/bulk1 0770 root root",
        "mkdir /sys/kernel/config/usb_gadget/g1",
        "write /sys/kernel/config/usb_gadget/g1/idVendor 0x2ca3",
        "write /sys/kernel/config/usb_gadget/g1/idProduct 0x0020",
        "mkdir /sys/kernel/config/usb_gadget/g1/strings/0x409",
        "write /sys/kernel/config/usb_gadget/g1/strings/0x409/serialnumber N3SDADB",
        "write /sys/kernel/config/usb_gadget/g1/strings/0x409/manufacturer DJI",
        'write /sys/kernel/config/usb_gadget/g1/strings/0x409/product "Goggles_N3"',
        "mkdir /sys/kernel/config/usb_gadget/g1/configs/c.1",
        "mkdir /sys/kernel/config/usb_gadget/g1/configs/c.1/strings/0x409",
        "write /sys/kernel/config/usb_gadget/g1/configs/c.1/strings/0x409/configuration adb",
        "mkdir /sys/kernel/config/usb_gadget/g1/functions/rndis.0",
        "mkdir /sys/kernel/config/usb_gadget/g1/functions/mass_storage.0",
        "mkdir /sys/kernel/config/usb_gadget/g1/functions/ffs.bulk",
        "mkdir /sys/kernel/config/usb_gadget/g1/functions/ffs.bulk4",
        "mkdir /sys/kernel/config/usb_gadget/g1/functions/ffs.bulk5",
        "mkdir /sys/kernel/config/usb_gadget/g1/functions/ffs.bulk6",
        "mkdir /sys/kernel/config/usb_gadget/g1/functions/ffs.bulk1",
        "mkdir /sys/kernel/config/usb_gadget/g1/functions/ffs.adb",
        "mount functionfs adb /dev/usb-ffs/adb mode=0777,uid=2000,gid=2000",
        "mount functionfs bulk /dev/usb-ffs/bulk mode=0777,uid=2000,gid=2000",
        "mount functionfs bulk4 /dev/usb-ffs/bulk4 mode=0777,uid=2000,gid=2000",
        "mount functionfs bulk5 /dev/usb-ffs/bulk5 mode=0777,uid=2000,gid=2000",
        "mount functionfs bulk6 /dev/usb-ffs/bulk6 mode=0777,uid=2000,gid=2000",
        "mount functionfs bulk1 /dev/usb-ffs/bulk1 mode=0777,uid=2000,gid=2000",
        "setprop service.adb.tcp.port -1",
        # Enforcing ADB su cannot set sys.usb.config (system_radio_prop), so
        # boot directly into the composite profile with DUML MI4 + ADB.
        "setprop sys.usb.config rndis,mass_storage,bulk,acm,adb",
    ]
    cfg["on property:sys.usb.config=none"] = [
        'write /sys/kernel/config/usb_gadget/g1/UDC ""',
        "stop adbd",
        *[
            f"rm /sys/kernel/config/usb_gadget/g1/configs/c.1/f{index}"
            for index in range(1, 9)
        ],
        "setprop sys.usb.state ${sys.usb.config}",
    ]
    cfg["on property:sys.usb.config=adb"] = [
        "start adbd",
        "wait /dev/usb-ffs/adb/ep2 5",
        "wait /sys/class/udc/f9100000.usb 5",
        *_usb_detach_actions(),
        *_usb_function_actions("adb", ((1, "ffs.adb"),), maxpacket=False),
    ]
    cfg["on property:sys.usb.config=rndis,mass_storage,bulk,acm,adb"] = [
        *_usb_prepare_actions(include_adb=True),
        *_usb_detach_actions(),
        *_usb_function_actions(
            "rndis,mass_storage,bulk,acm,adb",
            (
                (1, "rndis.0"), (2, "mass_storage.0"), (3, "ffs.bulk"),
                (4, "ffs.bulk4"), (5, "ffs.bulk5"), (6, "ffs.bulk6"),
                (7, "ffs.bulk1"), (8, "ffs.adb"),
            ),
            maxpacket=True,
        ),
    ]
    cfg["on property:sys.usb.config=rndis,mass_storage,bulk,acm"] = [
        *_usb_prepare_actions(include_adb=False),
        *_usb_detach_actions(),
        *_usb_function_actions(
            "rndis,mass_storage,bulk,acm",
            (
                (1, "rndis.0"), (2, "mass_storage.0"), (3, "ffs.bulk"),
                (4, "ffs.bulk4"), (5, "ffs.bulk5"), (6, "ffs.bulk6"),
                (7, "ffs.bulk1"),
            ),
            maxpacket=True,
        ),
    ]

    # Remaining stock integration services
    extras = service_sections(stock["init.rc"], N3_ROOT_SERVICES)
    for name, svc_set in N3_INTEGRATION_SERVICE_SOURCES.items():
        src = stock["system_init"][name]
        if name == "vold.rc":
            src = re.sub(rb"\\[ \t]*\r?\n[ \t]*", b" ", src)
        extras.update(service_sections(src, svc_set))
    if cfg.keys() & extras.keys():
        raise ValueError(f"overlapping init sections: {sorted(cfg.keys() & extras.keys())}")
    cfg.update(extras)

    # Optional ODJI selector preload, loaded only by the stock UI service.
    if odji_menu:
        glasses_headers = [h for h in cfg if h.startswith("service dji_glasses ")]
        if len(glasses_headers) != 1:
            raise ValueError("expected exactly one stock dji_glasses service for odji_menu")
        glasses_header = glasses_headers[0]
        glasses_actions = list(cfg[glasses_header])
        if any("ld_preload" in line.lower() for line in glasses_actions):
            raise ValueError("stock dji_glasses service already sets LD_PRELOAD")
        glasses_actions.extend([
            f"setenv LD_PRELOAD {ODJI_MENU_PRELOAD}",
            f"setenv {ODJI_MENU_ENV} 1",
        ])
        cfg[glasses_header] = glasses_actions

    # Generic custom-OS handoff point. The optional service uses stock
    # dji_glasses only as the known-good dji_services carrier and never stops
    # the stock UI; a missing/broken preload or script exits and stock UI stays.
    if custom_os_hook is not None:
        service_header = f"service {custom_os_hook['service']} {custom_os_hook['carrier']}"
        if service_header in cfg or service_header in extras:
            raise ValueError(f"custom_os hook service collides with existing section: {service_header}")
        cfg[service_header] = [
            "user root",
            "group root system input",
            "disabled",
            "oneshot",
            "setenv PATH /system/bin:/system/xbin:/vendor/bin",
            f"setenv LD_PRELOAD {custom_os_hook['preload']}",
            "setenv N3_CUSTOM_OS 1",
            f"setenv {CUSTOM_OS_SCRIPT_ENV} {custom_os_hook['script']}",
        ]
    handoff_actions = ["setprop sys.n3_sd_os.handoff_ready 1"]
    if custom_os_hook is not None:
        handoff_actions.append(f"start {custom_os_hook['service']}")
    handoff_trigger = custom_os_hook["trigger"] if custom_os_hook else "sd_os_handoff"
    handoff_key = f"on {handoff_trigger}"
    if handoff_key in cfg:
        raise ValueError(f"custom_os hook trigger collides with existing section: {handoff_key}")
    cfg[handoff_key] = handoff_actions

    # Safety assertions
    declared = [h.split()[1] for h in cfg if h.startswith("service ")]
    if len(set(declared)) != len(declared) or N3_EXCLUDED_SERVICES.intersection(declared):
        raise ValueError("excluded or duplicate service in generated sdsvc.x")
    allowed_preloads = set()
    if odji_menu:
        allowed_preloads.add(f"setenv LD_PRELOAD {ODJI_MENU_PRELOAD}")
    if custom_os_hook is not None:
        allowed_preloads.add(f"setenv LD_PRELOAD {custom_os_hook['preload']}")
    for h, acts in cfg.items():
        if any(p in h for p in N3_EXCLUDED_PROPERTIES) or any(
            name in h.lower() for name in N3_FORBIDDEN_VENDOR_NAMES
        ):
            raise ValueError(f"excluded or forbidden section header: {h}")
        for line in acts:
            low = line.lower()
            words = line.split()
            if words and words[0] in {"start", "stop", "restart"} and len(words) >= 2:
                if words[1] not in declared:
                    raise ValueError(f"action references undefined service: {line}")
            if (
                (words and words[0] in {"exec", "exec_start", "mount_all", "pre_mount_all", "installkey", "class_start"})
                or ("/dev/block/" in line and not line.startswith((
                    "mkdir /dev/block/by-name ",
                    "symlink /dev/block/dm-0 /dev/block/by-name/factory_raw",
                    "symlink /dev/block/dm-1 /dev/block/by-name/cali_raw1",
                    "restorecon /dev/block/by-name/factory_raw",
                    "restorecon /dev/block/by-name/cali_raw1",
                )))
                or any(name in low for name in N3_FORBIDDEN_VENDOR_NAMES)
                or any(p in line for p in N3_EXCLUDED_PROPERTIES)
                or "start_dji_system" in line
                or "init_part" in line
                or "upgrade_test" in line
            ):
                raise ValueError(f"forbidden action in N3 SD init profile: {line}")
            if "ld_preload" in low and line not in allowed_preloads:
                raise ValueError(f"unexpected LD_PRELOAD in N3 SD init profile: {line}")

    header_lines = [
        f"# Build {profile_data["build_incremental"]} N3 SD OS init profile "
        f"(generated from stock N3 build {profile_data["build_incremental"]}; subtree {pins["subtree_name"]}).",
        "# Generic custom-OS integration point: on sd_os_handoff (no vendor-specific boot script embedded).",
    ]
    if custom_os_hook is not None:
        header_lines.append(
            f"# Optional generic custom-OS hook: service {custom_os_hook['service']} "
            f"preloads {custom_os_hook['preload']} and runs {custom_os_hook['script']}; stock UI fallback stays armed."
        )
    if odji_menu:
        header_lines.append(
            f"# Optional stock-menu ODJI OS selector: stock dji_glasses preloads {ODJI_MENU_PRELOAD}."
        )
    rendered = "\n".join(header_lines) + "\n\n" + "\n\n".join(
        "\n".join([h, *(f"    {l}" for l in acts)]) for h, acts in cfg.items()
    ) + "\n"
    return rendered.encode("utf-8")


def generate_dvr_storage_json(stock: dict) -> bytes:
    patched = replace_once(
        stock["media_storage_conf.json"],
        b'"vold_client_id": "DUSS_STORAGE_UNKNOWN"',
        b'"vold_client_id": "DUSS_STORAGE_EMMC0"',
    )
    return replace_once(patched, b'"check_speed": true', b'"check_speed": false')


def generate_fstab_files(stock: dict, templates_dir: Path) -> tuple[bytes, bytes]:
    sd_fstab = (templates_dir / "sd_android.fstab").read_bytes().replace(b"\r\n", b"\n")
    early = (templates_dir / "sd_android_early_mount.rc").read_bytes().replace(b"\r\n", b"\n")
    media_rows = [l for l in stock["fstab.e3t"].splitlines() if l.startswith(b"/dev/block/by-name/media")]
    if len(media_rows) != 1:
        raise ValueError("expected one N3 stock /dev/block/by-name/media row")
    vold = sd_fstab.rstrip() + b"\n" + media_rows[0] + b"\n"
    return sd_fstab, vold, early


def render_bootstrap(sd_init_rc: bytes, sd_fstab: bytes, early_rc: bytes,
                     dvr_storage: bytes, stock: dict, templates_dir: Path,
                     profile_data: dict, root_uuid: str | None = None,
                     fixture_id: str | None = None, attempt: str | None = None) -> bytes:
    pins = profile_data["stock_hashes"]
    boot_modules = list(profile_data["boot_modules"])
    raw = (templates_dir / "sd_android_bootstrap.sh").read_text(encoding="utf-8").replace("\r\n", "\n")
    root_uuid = root_uuid or pins["example_root_uuid"]
    fixture_id = fixture_id or pins["fixture_id"]
    attempt = attempt or pins["attempt"]
    module_lines = "\n".join(
        f"{sha256_bytes(stock['modules'][m])}  system/lib/modules/{m}.ko" for m in boot_modules
    ) + "\n"
    replacements = {
        "ATTEMPT": attempt,
        "ROOT_UUID": root_uuid,
        "FIXTURE_ID": fixture_id,
        "INIT_HASH": pins["stock_init_sha256"],
        "INIT_RC_HASH": pins["stock_init_rc_sha256"],
        "INIT_DEVTMPFS_HASH": pins["stock_init_devtmpfs_rc_sha256"],
        "INIT_ENVIRON_HASH": pins["stock_init_environ_rc_sha256"],
        "RC_HASH": sha256_bytes(sd_init_rc),
        "FSTAB_HASH": sha256_bytes(sd_fstab),
        "EARLY_MOUNT_RC_HASH": sha256_bytes(early_rc),
        "DJI_JSON_HASH": pins["stock_dji_json_sha256"],
        "STORAGE_JSON_HASH": pins["stock_media_storage_conf_sha256"],
        "MODULE_HASHES": module_lines,
        "MODULE_PATHS": " ".join(f"system/lib/modules/{m}.ko" for m in boot_modules),
        "VENDOR_UUID": pins["stock_vendor_uuid"],
        "PARTITION_DEVICE": (templates_dir / "partition_device.sh").read_text(encoding="utf-8").replace("\r\n", "\n").rstrip("\n"),
    }
    for key, val in replacements.items():
        tok = f"@{key}@"
        if tok not in raw:
            raise ValueError(f"missing placeholder {tok} in bootstrap template")
        raw = raw.replace(tok, val)
    if "@" in raw:
        leftovers = sorted(set(re.findall(r"@[A-Z][A-Z0-9_]*@", raw)))
        if leftovers:
            raise ValueError(f"unresolved bootstrap placeholders: {leftovers}")
    return raw.encode("utf-8")


