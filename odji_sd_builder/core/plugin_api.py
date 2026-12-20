"""Generic plugin contract for goggle-family SD-card OS builders.

The core owns profile loading/validation, shared artifact/CPIO helpers and CLI
orchestration; a plugin owns all device-family-specific work. Plugins must not
include vendor binaries or firmware; they operate on stock artifacts supplied
locally by the user.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..profile import Profile


class PluginError(RuntimeError):
    """Base error raised by plugin loading, validation or builds."""


class PluginNotFoundError(PluginError):
    """No usable plugin is registered/importable for a profile's plugin name."""


class StockValidationError(PluginError):
    """The supplied stock directory is missing inputs or fails a pinned hash."""


class BuildError(PluginError):
    """A local build failed."""


@dataclass
class BuildOptions:
    """Host-side paths and non-secret switches for one local build."""
    stock_dir: Path
    work_dir: Path
    out_dir: Path
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class BuildResult:
    """What a plugin produced; paths are local build outputs, never firmware."""
    out_dir: Path
    files: dict[str, Path]
    manifest: dict[str, Any] = field(default_factory=dict)


class GogglePlugin(Protocol):
    """Interface implemented by each goggle-family plugin package.

    ``validate_stock`` fails closed unless ``stock_dir`` matches the profile's
    pinned inputs, and should return a JSON-serialisable report (a mapping is
    printed by the CLI; ``None`` is accepted for simple plugins).
    ``plan`` is optional: when implemented it receives ``BuildOptions`` (with
    ``out_dir`` possibly unset by the CLI) and returns a JSON-serialisable plan.
    """
    name: str

    def validate_stock(self, profile: Profile, stock_dir: Path) -> Any:
        """Fail closed unless stock_dir matches profile's pinned inputs."""
        ...

    def build(self, profile: Profile, opts: BuildOptions) -> BuildResult:
        """Build an SD OS payload from the user's own stock artifacts."""
        ...
