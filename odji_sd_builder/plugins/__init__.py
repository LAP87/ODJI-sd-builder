"""Plugin registry for goggle-family-specific build adapters."""

PLUGIN_API_VERSION = 1

# Plugin modules register their public metadata in PLUGIN.
PLUGIN_NAMES = ("g3", "n3", "g2")


def describe_plugins() -> list[dict]:
    from importlib import import_module

    out = []
    for name in PLUGIN_NAMES:
        try:
            mod = import_module(f"{__name__}.{name}")
            out.append(dict(mod.PLUGIN))
        except ModuleNotFoundError:
            continue
    return out
