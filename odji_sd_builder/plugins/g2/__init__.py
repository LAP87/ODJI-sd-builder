"""Goggles 2 plugin scaffold (e3t_zv900, build 19109 / 10.00.81.84)."""

from .plugin import G2Plugin, get_plugin

PLUGIN = {
    "name": "g2",
    "api_version": 1,
    "status": "partial",
    "devices": ["e3t_zv900"],
    "profiles": ["g2-19109"],
    "entrypoints": ["validate_stock", "plan"],
    "license": "MIT",
}

__all__ = ["G2Plugin", "PLUGIN", "get_plugin"]
