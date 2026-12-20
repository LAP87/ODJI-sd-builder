"""Declarative, fail-closed SD OS build profiles."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
REQUIRED_FIELDS = {
    "schema_version",
    "id",
    "family",
    "plugin",
    "device",
    "device_name",
    "firmware_version",
    "build_incremental",
    "kernel_release",
    "status",
    "source",
}


class ProfileError(ValueError):
    """A profile is missing, malformed, or not usable."""


@dataclass(frozen=True)
class Profile:
    path: Path
    data: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.data["id"])

    @property
    def status(self) -> str:
        return str(self.data["status"])

    @property
    def family(self) -> str:
        return str(self.data["family"])

    @property
    def plugin(self) -> str:
        return str(self.data["plugin"])

    @property
    def device(self) -> str:
        return str(self.data["device"])

    @property
    def firmware_version(self) -> str:
        return str(self.data["firmware_version"])

    @property
    def build_incremental(self) -> str:
        return str(self.data["build_incremental"])

    @property
    def kernel_release(self) -> str:
        return str(self.data["kernel_release"])

    @property
    def stock_hashes(self) -> dict[str, Any]:
        hashes = self.data.get("stock_hashes")
        return dict(hashes) if isinstance(hashes, dict) else {}


def validate_profile(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ProfileError("profile root must be a JSON object")
    missing = sorted(REQUIRED_FIELDS - set(data))
    if missing:
        raise ProfileError(f"profile is missing required fields: {', '.join(missing)}")
    if data["schema_version"] != SCHEMA_VERSION:
        raise ProfileError(
            f"unsupported profile schema_version={data['schema_version']!r}; "
            f"expected {SCHEMA_VERSION}"
        )
    if data["status"] not in {"ready", "partial", "planned"}:
        raise ProfileError(f"invalid status: {data['status']!r}")
    if data["status"] == "ready":
        if not isinstance(data.get("stock_hashes"), dict) or not data["stock_hashes"]:
            raise ProfileError("ready profile requires non-empty stock_hashes")
        if not data["kernel_release"] or not data["firmware_version"] or not data["build_incremental"]:
            raise ProfileError("ready profile requires firmware_version, build_incremental and kernel_release")
    if data.get("custom_os") is not None:
        from .core.overlay import OverlayError, validate_custom_os_profile

        try:
            validate_custom_os_profile(data["custom_os"])
        except OverlayError as exc:
            raise ProfileError(f"invalid custom_os block: {exc}") from exc
    return data


def load_profile(path: Path) -> Profile:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ProfileError(f"profile not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ProfileError(f"invalid JSON in {path}: {exc}") from exc
    return Profile(path=path, data=validate_profile(data))


def list_profiles(directory: Path) -> list[Profile]:
    if not directory.is_dir():
        raise ProfileError(f"profiles directory not found: {directory}")
    profiles = []
    for path in sorted(directory.glob("*.json")):
        profiles.append(load_profile(path))
    return profiles


def find_profile(profiles: list[Profile], profile_id: str) -> Profile:
    matches = [p for p in profiles if p.id == profile_id]
    if not matches:
        raise ProfileError(f"unknown profile: {profile_id}")
    if len(matches) > 1:
        raise ProfileError(f"duplicate profile id: {profile_id}")
    return matches[0]
