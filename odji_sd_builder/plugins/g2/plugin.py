"""Goggles 2 plugin scaffold (own implementation from OpenDJI observations).

The production G2 kernel/FDT pins are not yet available, so this plugin only
validates a known stock tree and refuses to build. The profile remains
``partial`` and fails closed on unknown builds.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ...core.plugin_api import BuildError, BuildOptions, BuildResult, StockValidationError
from ...profile import Profile
from .stock import validate_g2_stock


class G2Plugin:
    name = "g2"

    def validate_stock(self, profile: Profile, stock_dir: Path) -> dict[str, Any]:
        if profile.family != "g2" or profile.device != "e3t_zv900":
            raise StockValidationError(
                f"profile {profile.id} is not a Goggles 2 (g2/e3t_zv900) profile"
            )
        return validate_g2_stock(profile, stock_dir)

    def plan(self, profile: Profile, opts: BuildOptions) -> dict[str, Any]:
        report = self.validate_stock(profile, opts.stock_dir)
        return {
            "profile": profile.id,
            "plugin": self.name,
            "status": profile.status,
            "ready": False,
            "custom_os_configured": report["custom_os_configured"],
            "boot_modules": report["boot_modules"],
            "kernel_image_size": report["kernel_image_size"],
            "stock_validation": report,
            "blockers": list(profile.data.get("blockers", [])),
        }

    def build(self, profile: Profile, opts: BuildOptions) -> BuildResult:
        raise BuildError(
            f"G2 profile {profile.id} is {profile.status}: production kernel/FDT pins and "
            "G2 boot transforms are not yet derived; refusing to build"
        )


def get_plugin() -> G2Plugin:
    return G2Plugin()
