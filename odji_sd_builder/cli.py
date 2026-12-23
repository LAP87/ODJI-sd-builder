"""Command-line entry point for ODJI SD Builder."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from .core.plugin_api import BuildOptions, PluginError
from .core.registry import load_plugin
from .profile import Profile, ProfileError, find_profile, list_profiles, load_profile

REPO_PROFILES = Path(__file__).resolve().parent.parent / "profiles"


def profiles_dir() -> Path:
    override = os.environ.get("ODJI_SD_BUILDER_PROFILES")
    return Path(override) if override else REPO_PROFILES


def _load_profiles(args: argparse.Namespace) -> list[Profile]:
    return list_profiles(Path(args.profiles_dir or profiles_dir()))


def _selected_profile(args: argparse.Namespace) -> Profile:
    return find_profile(_load_profiles(args), args.profile)


def _parse_options(pairs: list[str] | None) -> dict[str, Any]:
    options: dict[str, Any] = {}
    for item in pairs or []:
        if "=" not in item:
            raise ValueError(f"--option expects KEY=VALUE, got {item!r}")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"empty --option key in {item!r}")
        options[key] = value
    return options


def _build_options(args: argparse.Namespace, profile: Profile) -> BuildOptions:
    options = _parse_options(getattr(args, "option", None))
    if getattr(args, "root_uuid", None):
        options["root_uuid"] = args.root_uuid
    if getattr(args, "attempt", None):
        options["attempt"] = args.attempt
    if getattr(args, "zig", None):
        options["zig"] = args.zig
    if getattr(args, "overlay", None):
        overlay_path = str(Path(args.overlay))
        options["overlay"] = overlay_path
        options.setdefault("custom_os", overlay_path)
    if getattr(args, "overlay_root", None):
        options["overlay_root"] = str(Path(args.overlay_root))
    out_dir = Path(args.out) if getattr(args, "out", None) else Path(".")
    work_dir = Path(args.work) if getattr(args, "work", None) else out_dir / ".work"
    return BuildOptions(
        stock_dir=Path(args.stock),
        work_dir=work_dir,
        out_dir=out_dir,
        options=options,
    )


def _validate_overlay_arg(args: argparse.Namespace, profile: Any = None):
    """Validate --overlay/--overlay-root for plan/build using the profile policy."""
    from .core.overlay import policy_from_profile, validate_overlay

    overlay = getattr(args, "overlay", None)
    if not overlay:
        return None
    policy = policy_from_profile(profile.data) if profile is not None else None
    return validate_overlay(
        Path(overlay), getattr(args, "overlay_root", None), policy=policy
    )


def _parse_map_pairs(pairs: list[str] | None, what: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in pairs or []:
        if "=" not in item:
            raise ValueError(f"{what} expects KEY=VALUE, got {item!r}")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key or not value:
            raise ValueError(f"{what} expects non-empty KEY=VALUE, got {item!r}")
        result[key] = value
    return result


def _overlay_policy_for_args(args: argparse.Namespace):
    from .core.overlay import policy_from_profile

    if getattr(args, "profile", None):
        profile = _selected_profile(args)
        return profile, policy_from_profile(profile.data)
    return None, None


def cmd_validate_overlay(args: argparse.Namespace) -> int:
    from .core.overlay import overlay_report, validate_overlay

    _profile, policy = _overlay_policy_for_args(args)
    validated = validate_overlay(
        Path(args.manifest), args.overlay_root, policy=policy
    )
    report = overlay_report(validated)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    else:
        counts = report["counts"]
        print(
            f"OK overlay {report['name']} {report['version']} kind={report['kind']} "
            f"files={counts['files']} dirs={counts['dirs']} "
            f"manifest_sha256={report['manifest_sha256']} "
            f"overlay_digest={report['overlay_digest']}"
        )
    return 0


def cmd_stage_overlay(args: argparse.Namespace) -> int:
    from .core.overlay import overlay_report, stage_overlay, validate_overlay

    _profile, policy = _overlay_policy_for_args(args)
    validated = validate_overlay(
        Path(args.manifest), args.overlay_root, policy=policy
    )
    destinations = _parse_map_pairs(args.map, "--map")
    report = stage_overlay(
        validated,
        destinations or None,
        tree_root=args.dest_root,
        overwrite=bool(args.overwrite),
    )
    result = {"overlay": overlay_report(validated), "stage": report}
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
    else:
        print(
            f"Staged {report['staged_files']} files and {report['staged_dirs']} dirs "
            f"(overlay_digest={report['overlay_digest']})"
        )
        for root, path in report["destinations"].items():
            print(f"  {root} -> {path}")
        for warning in report["warnings"]:
            print(f"warning: {warning}")
    return 0


def cmd_bake_overlay_ext4(args: argparse.Namespace) -> int:
    from .core.overlay import bake_overlay_into_ext4_copy, validate_overlay

    _profile, policy = _overlay_policy_for_args(args)
    validated = validate_overlay(
        Path(args.manifest), args.overlay_root, policy=policy
    )
    prefixes = _parse_map_pairs(args.map, "--map")
    report = bake_overlay_into_ext4_copy(
        validated, Path(args.source_image), Path(args.dest_image),
        target_prefixes=prefixes, only_roots=args.only_root,
        overwrite=bool(args.overwrite),
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    else:
        print(
            f"Baked overlay into image copy {report['dest_image']} "
            f"files={report['staged_files']} dirs={report['staged_dirs']} "
            f"sha256={report['dest_sha256']}"
        )
        for line in report["image_paths"]["files"]:
            print(f"  {line['target']} -> {line['image_path']}")
    return 0


def cmd_list_profiles(args: argparse.Namespace) -> int:
    profiles = _load_profiles(args)
    if args.json:
        print(json.dumps([
            {
                "id": p.id,
                "family": p.family,
                "device": p.device,
                "firmware_version": p.firmware_version,
                "build_incremental": p.build_incremental,
                "status": p.status,
            }
            for p in profiles
        ], indent=2, sort_keys=True))
    else:
        for p in profiles:
            print(f"{p.id:18} {p.family:4} {p.device:12} fw={p.firmware_version} build={p.build_incremental} [{p.status}]")
    return 0


def cmd_show_profile(args: argparse.Namespace) -> int:
    p = find_profile(_load_profiles(args), args.id)
    print(json.dumps(p.data, indent=2, sort_keys=True))
    return 0


def cmd_validate_profile(args: argparse.Namespace) -> int:
    p = load_profile(Path(args.path))
    print(f"OK {p.id}: family={p.family} device={p.device} fw={p.firmware_version} build={p.build_incremental} status={p.status}")
    return 0


def cmd_list_plugins(args: argparse.Namespace) -> int:
    from .plugins import describe_plugins

    plugins = describe_plugins()
    if args.json:
        print(json.dumps(plugins, indent=2, sort_keys=True))
    else:
        for p in plugins:
            print(f"{p.get('name', '?'):6} {p.get('status', '?'):8} {', '.join(p.get('devices', []))}")
    return 0


def cmd_dvr(args: argparse.Namespace) -> int:
    from .dvr import DvrError, run_dvr

    try:
        result = run_dvr(
            args.action,
            serial=args.serial,
            helper=args.helper,
            remote_helper=args.remote_helper,
            adb=args.adb,
            seconds=args.seconds,
            fps=args.fps,
            record_id=args.id,
            wait_ms=args.wait_ms,
            pull_dir=args.pull,
        )
    except (DvrError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
    else:
        print(result.get("output", "").rstrip())
        if result.get("pulled"):
            print(f"Pulled to {result['pulled']}")
        elif result.get("pull_error"):
            print(f"error: pull failed: {result['pull_error']}", file=sys.stderr)
    return 0 if result.get("ok") else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    from .core.platform import doctor_report

    report = doctor_report(
        Path(args.profiles_dir or profiles_dir()),
        options={"zig": args.zig, "adb": args.adb},
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    else:
        host = report["host"]
        print(f"host: {host['os']} {host['release']} ({host['machine']}), tier {host['support_tier']}")
        print(f"python: {host['python']} ({host['python_executable']})")
        tools = report["tools"]
        for name in ("zig", "adb", "mkfs_ext4", "debugfs", "tune2fs"):
            print(f"tool {name:10} {tools.get(name) or 'missing'}")
        for name, ok in (("pyelftools", tools["pyelftools"]), ("pyusb", tools["pyusb"])):
            print(f"module {name:8} {'present' if ok else 'missing'}")
        for p in report["profiles"]:
            print(f"profile {p['id']:18} {p['family']:4} [{p['status']}]")
        for warning in report["warnings"]:
            print(f"warning: {warning}")
    return 0


def cmd_validate_stock(args: argparse.Namespace) -> int:
    profile = _selected_profile(args)
    plugin = load_plugin(profile.plugin)
    report = plugin.validate_stock(profile, Path(args.stock))
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    else:
        print(
            f"OK {profile.id} stock verified ({plugin.name}): "
            f"kernel={report.get('kernel_release')} modules={report.get('modules')}"
            if isinstance(report, dict)
            else f"OK {profile.id} stock verified ({plugin.name})"
        )
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    from .core.overlay import custom_os_plan_fields

    profile = _selected_profile(args)
    plugin = load_plugin(profile.plugin)
    opts = _build_options(args, profile)
    validated = _validate_overlay_arg(args, profile)
    plan_fn = getattr(plugin, "plan", None)
    if callable(plan_fn):
        plan = plan_fn(profile, opts)
    else:
        report = plugin.validate_stock(profile, opts.stock_dir)
        plan = {
            "profile": profile.id,
            "plugin": plugin.name,
            "stock_dir": str(opts.stock_dir),
            "out_dir": str(opts.out_dir),
            "stock_validation": report,
        }
    if validated is not None or profile.data.get("custom_os") is not None:
        plan["custom_os"] = custom_os_plan_fields(profile.data, validated)
    if args.json:
        print(json.dumps(plan, indent=2, sort_keys=True, default=str))
    else:
        print(f"Plan for {profile.id} ({plugin.name})")
        for key in sorted(plan):
            if key == "steps":
                print("steps:")
                for step in plan[key]:
                    print(f"  - {step}")
            else:
                print(f"{key}: {plan[key]}")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    from .core.overlay import custom_os_plan_fields

    profile = _selected_profile(args)
    plugin = load_plugin(profile.plugin)
    if profile.status != "ready":
        raise PluginError(f"profile {profile.id} is {profile.status}, not ready for build")
    opts = _build_options(args, profile)
    validated = _validate_overlay_arg(args, profile)
    if args.work:
        opts.work_dir.mkdir(parents=True, exist_ok=True)
        result = plugin.build(profile, opts)
    else:
        with tempfile.TemporaryDirectory(prefix=f"odji-sd-builder-{profile.id}-") as tmp:
            opts.work_dir = Path(tmp)
            result = plugin.build(profile, opts)
    if validated is not None or profile.data.get("custom_os") is not None:
        fields = custom_os_plan_fields(profile.data, validated)
        if isinstance(result.manifest, dict):
            result.manifest["custom_os"] = fields
    if args.json:
        out = {
            "profile": profile.id,
            "plugin": plugin.name,
            "out_dir": str(result.out_dir),
            "files": {name: str(path) for name, path in result.files.items()},
            "manifest": result.manifest,
        }
        if isinstance(result.manifest, dict) and "custom_os" in result.manifest:
            out["custom_os"] = result.manifest["custom_os"]
        print(json.dumps(out, indent=2, sort_keys=True, default=str))
        return 0
    print(f"Built {profile.id} ({plugin.name}) into {result.out_dir}")
    for name, path in result.files.items():
        if "/" not in name:
            size = path.stat().st_size if path.is_file() else 0
            print(f"  {name:24} {size:>10} bytes  {path}")
    return 0


def _add_profile_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profile", required=True, help="profile id (e.g. n3-29024)")
    parser.add_argument("--profiles-dir", type=Path)


def _add_common_build_args(parser: argparse.ArgumentParser, require_out: bool) -> None:
    _add_profile_arg(parser)
    parser.add_argument("--stock", required=True, type=Path, help="directory of user-supplied stock artifacts")
    parser.add_argument("--out", required=require_out, type=Path,
                        help="local output directory")
    parser.add_argument("--work", type=Path, help="optional work directory (default: temporary dir)")
    parser.add_argument("--root-uuid", help="override profile example_root_uuid with the target card's root UUID")
    parser.add_argument("--attempt", help="override the derived attempt token (hex)")
    parser.add_argument("--zig", help="path to Zig 0.15.2+ compiler (or use $ZIG/PATH)")
    parser.add_argument("--option", action="append", metavar="KEY=VALUE",
                        help="plugin-specific option (N3/G2: warm_kernel, init_capture, stock_fdt, "
                             "system, vendor, rootfs, alpine_initramfs, verify_parity, "
                             "selinux=permissive|enforcing, custom_os_hook=1, "
                             "odji_menu=1, autoboot=1, runtime_selinux=1)")
    parser.add_argument("--overlay", type=Path, metavar="PATH",
                        help="optional local custom-OS overlay directory (overlay.json) or manifest file")
    parser.add_argument("--overlay-root", type=Path,
                        help="overlay source root when --overlay is a manifest outside it")
    parser.add_argument("--json", action="store_true")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="odji-sd-builder", description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    lp = sub.add_parser("list-profiles", help="list profiles in profiles/ (or --profiles-dir)")
    lp.add_argument("--profiles-dir", type=Path)
    lp.add_argument("--json", action="store_true")
    lp.set_defaults(fn=cmd_list_profiles)

    sp = sub.add_parser("show-profile", help="print a profile as JSON")
    sp.add_argument("id")
    sp.add_argument("--profiles-dir", type=Path)
    sp.set_defaults(fn=cmd_show_profile)

    vp = sub.add_parser("validate-profile", help="validate a single profile JSON file")
    vp.add_argument("path")
    vp.set_defaults(fn=cmd_validate_profile)

    lpl = sub.add_parser("list-plugins", help="list plugin metadata")
    lpl.add_argument("--json", action="store_true")
    lpl.set_defaults(fn=cmd_list_plugins)

    dvr = sub.add_parser(
        "dvr",
        help="control the stock DVR (NormalRecord) on a connected N3/G3/G2 over ADB",
        epilog=(
            "Requires the odji-dvrctl helper (build it with tools/dvr/build.sh "
            "or pass --helper). The helper is pushed to /data/local/tmp and run "
            "on the device; use record --seconds N --pull DIR to record to the SD "
            "card and copy the clip back. Avoid --id 1 (BackgroundRecord writes "
            "to internal eMMC storage)."
        ),
    )
    dvr.add_argument("action", choices=["status", "info", "start", "stop", "record", "fps"])
    dvr.add_argument("--serial", required=True, help="ADB serial of the goggles (e.g. N3SDADB)")
    dvr.add_argument("--helper", type=Path, help="path to built odji-dvrctl (default tools/dvr/build/odji-dvrctl or $ODJI_DVRCTL)")
    dvr.add_argument(
        "--remote-helper",
        help="on-device helper path (default /data/local/tmp/odji-dvrctl or "
             "$ODJI_DVR_REMOTE_HELPER; use e.g. /data/local/odji-dvrctl on G2 stock)",
    )
    dvr.add_argument("--adb", help="adb executable or path (or use $ADB/PATH)")
    dvr.add_argument("--seconds", type=float, help="recording seconds for 'record'")
    dvr.add_argument("--fps", help="frame rate for start/record/fps, e.g. 60000/1001")
    dvr.add_argument("--id", type=int, default=0, help="record id (0 NormalRecord/SD; avoid 1 BackgroundRecord/eMMC)")
    dvr.add_argument("--wait-ms", type=int, help="state-change timeout in ms")
    dvr.add_argument("--pull", type=Path, help="pull the finished clip into this host directory")
    dvr.add_argument("--json", action="store_true")
    dvr.set_defaults(fn=cmd_dvr)

    doc = sub.add_parser("doctor", help="report host platform, tools, plugins and profiles (no device access)")
    doc.add_argument("--profiles-dir", type=Path)
    doc.add_argument("--zig", help="explicit path to Zig (or use $ZIG/PATH)")
    doc.add_argument("--adb", help="explicit path to adb (or use $ADB/PATH)")
    doc.add_argument("--json", action="store_true")
    doc.set_defaults(fn=cmd_doctor)

    vs = sub.add_parser("validate-stock", help="verify user-supplied stock artifacts against a profile")
    _add_profile_arg(vs)
    vs.add_argument("--stock", required=True, type=Path)
    vs.add_argument("--json", action="store_true")
    vs.set_defaults(fn=cmd_validate_stock)

    vo = sub.add_parser(
        "validate-overlay",
        help="validate a local custom-OS overlay manifest and source files (host-only)",
    )
    vo.add_argument("--manifest", required=True, type=Path,
                    help="overlay manifest JSON or directory containing overlay.json")
    vo.add_argument("--overlay-root", type=Path,
                    help="overlay source directory (default: manifest parent)")
    vo.add_argument("--profile", help="optional profile id whose custom_os policy is applied")
    vo.add_argument("--profiles-dir", type=Path)
    vo.add_argument("--json", action="store_true")
    vo.set_defaults(fn=cmd_validate_overlay)

    so = sub.add_parser(
        "stage-overlay",
        help="stage a validated local overlay into host directory trees (host-only, no device access)",
    )
    so.add_argument("--manifest", required=True, type=Path)
    so.add_argument("--overlay-root", type=Path)
    so.add_argument("--dest-root", type=Path,
                    help="host tree where each target root maps to dest-root/<root without slash>")
    so.add_argument("--map", action="append", metavar="ROOT=DIR",
                    help="explicit target root mapping, e.g. --map /vendor=build/vendor")
    so.add_argument("--overwrite", action="store_true", help="replace existing regular file targets")
    so.add_argument("--profile", help="optional profile id whose custom_os policy is applied")
    so.add_argument("--profiles-dir", type=Path)
    so.add_argument("--json", action="store_true")
    so.set_defaults(fn=cmd_stage_overlay)

    bo = sub.add_parser(
        "bake-overlay-ext4",
        help="copy an ext4 image and bake a validated overlay into the copy with debugfs (host-only)",
    )
    bo.add_argument("--manifest", required=True, type=Path)
    bo.add_argument("--overlay-root", type=Path)
    bo.add_argument("--source-image", required=True, type=Path)
    bo.add_argument("--dest-image", required=True, type=Path)
    bo.add_argument("--map", action="append", metavar="ROOT=PREFIX", required=True,
                    help="in-image directory prefix for each overlay root, e.g. --map /vendor=/ "
                         "--map /data=/.n3-android-29024/data")
    bo.add_argument("--only-root", action="append", metavar="ROOT",
                    help="bake only entries under the specified root(s) (for split-partition images such as /vendor vs /data)")
    bo.add_argument("--overwrite", action="store_true",
                    help="replace an existing dest image or existing regular file targets")
    bo.add_argument("--profile", help="optional profile id whose custom_os policy is applied")
    bo.add_argument("--profiles-dir", type=Path)
    bo.add_argument("--json", action="store_true")
    bo.set_defaults(fn=cmd_bake_overlay_ext4)

    pl = sub.add_parser("plan", help="validate stock and print the plugin build plan")
    _add_common_build_args(pl, require_out=False)
    pl.set_defaults(fn=cmd_plan)

    bd = sub.add_parser(
        "build",
        help="build an SD payload locally from user-supplied stock artifacts",
        epilog=(
            "N3 canonical --stock layout: kernel/warm-kernel.img, kernel/init-capture.bin, "
            "fdt/stock.dtb, system/, vendor/, rootfs/ (init, init.rc, init.devtmpfs.rc, "
            "init.environ.rc, logo), optional alpine-initramfs-virt-aarch64. "
            "Use --root-uuid to match the UUID of your target N3ROOT card; "
            "the attempt token is derived from it unless --attempt is given."
        ),
    )
    _add_common_build_args(bd, require_out=True)
    bd.set_defaults(fn=cmd_build)

    args = ap.parse_args(argv)
    try:
        return int(args.fn(args))
    except (ProfileError, PluginError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
