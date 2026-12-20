"""Plugin discovery by a profile's ``plugin`` field."""
from __future__ import annotations

from importlib import import_module

from .plugin_api import GogglePlugin, PluginNotFoundError


def load_plugin(name: str) -> GogglePlugin:
    """Import ``odji_sd_builder.plugins.<name>`` and return its plugin object.

    A plugin package exports either ``get_plugin()`` (preferred) or a
    ``Plugin`` class/instance; anything exposing ``validate_stock`` and
    ``build`` is accepted.
    """
    if not name or not name.replace("_", "").isalnum():
        raise PluginNotFoundError(f"invalid plugin name: {name!r}")
    try:
        module = import_module(f"odji_sd_builder.plugins.{name}")
    except ModuleNotFoundError as exc:
        if exc.name in (f"odji_sd_builder.plugins.{name}", "odji_sd_builder.plugins"):
            raise PluginNotFoundError(f"plugin not found: {name}") from exc
        raise PluginNotFoundError(f"plugin {name!r} cannot be imported: {exc}") from exc

    factory = getattr(module, "get_plugin", None)
    if callable(factory):
        plugin = factory()
    else:
        plugin = getattr(module, "Plugin", None)
        if isinstance(plugin, type):
            plugin = plugin()
    if plugin is None:
        plugin = getattr(module, "PLUGIN_INSTANCE", None)
    if plugin is None or not hasattr(plugin, "validate_stock") or not hasattr(plugin, "build"):
        raise PluginNotFoundError(
            f"plugin {name!r} does not export get_plugin()/Plugin with validate_stock and build"
        )
    return plugin
