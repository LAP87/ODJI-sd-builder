"""Command-line entry point for ODJI SD Builder."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .profile import ProfileError, find_profile, list_profiles, load_profile

REPO_PROFILES = Path(__file__).resolve().parent.parent / "profiles"


def profiles_dir() -> Path:
    override = os.environ.get("ODJI_SD_BUILDER_PROFILES")
    return Path(override) if override else REPO_PROFILES


def cmd_list_profiles(args: argparse.Namespace) -> int:
    profiles = list_profiles(Path(args.profiles_dir or profiles_dir()))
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
    profiles = list_profiles(Path(args.profiles_dir or profiles_dir()))
    p = find_profile(profiles, args.id)
    print(json.dumps(p.data, indent=2, sort_keys=True))
    return 0


def cmd_validate_profile(args: argparse.Namespace) -> int:
    p = load_profile(Path(args.path))
    print(f"OK {p.id}: family={p.family} device={p.device} fw={p.firmware_version} build={p.build_incremental} status={p.status}")
    return 0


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

    args = ap.parse_args(argv)
    try:
        return int(args.fn(args))
    except ProfileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
