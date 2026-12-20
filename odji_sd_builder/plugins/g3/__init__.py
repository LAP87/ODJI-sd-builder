# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
"""Goggles 3 (G3) plugin.

Adapted from earlynerd/second-sight (g3_sd_os), MIT License,
Copyright (c) 2026 Second Sight contributors. See ATTRIBUTION.md and
THIRD_PARTY_NOTICES.md. No firmware files or DJI binaries are stored here.
"""

from .constants import (
    BuildProfile,
    detect_kernel_profile,
    load_build_profiles,
    profile_for_build,
    profile_for_release,
    profile_from_core,
)
from .plugin import (
    G3Plugin,
    PLUGIN_INSTANCE,
    Plugin,
    build,
    get_plugin,
    plan,
    plugin,
    validate_stock,
)

__all__ = [
    "PLUGIN",
    "BuildProfile",
    "G3Plugin",
    "PLUGIN_INSTANCE",
    "Plugin",
    "build",
    "detect_kernel_profile",
    "get_plugin",
    "load_build_profiles",
    "plan",
    "plugin",
    "profile_for_build",
    "profile_for_release",
    "profile_from_core",
    "validate_stock",
]

PLUGIN = {
    "name": "g3",
    "api_version": 1,
    "status": "ready",
    "devices": ["e3t_zv902"],
    "profiles": ["g3-35808", "g3-38460"],
    "entrypoints": ["validate_stock", "plan", "build"],
    "reference": "https://github.com/earlynerd/second-sight",
    "license": "MIT",
}
