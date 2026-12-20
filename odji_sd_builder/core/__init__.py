"""Firmware- and goggle-agnostic core for ODJI SD Builder.

The core must not contain device-specific constants or bundled vendor files;
those live in profiles/ and plugins/<family>/.
"""
from .plugin_api import (
    BuildError,
    BuildOptions,
    BuildResult,
    GogglePlugin,
    PluginError,
    PluginNotFoundError,
    StockValidationError,
)

__all__ = [
    "BuildError",
    "BuildOptions",
    "BuildResult",
    "GogglePlugin",
    "PluginError",
    "PluginNotFoundError",
    "StockValidationError",
]
