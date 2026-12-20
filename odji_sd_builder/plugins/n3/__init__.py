"""Goggles N3 plugin (e3t_zv300, fw 01.00.0900, build 29024).

Adapted from the ODJI N3 SD-card OS findings and the N3-adapted
earlynerd/second-sight (MIT) builder. No firmware, DJI binaries, keys or
serials are bundled; stock artifacts are user-supplied and hash-verified.
See plugins/n3/NOTICE.md and plugins/n3/stock.py for the expected stock layout.
"""

from .plugin import N3Plugin

PLUGIN = {
    "name": "n3",
    "api_version": 1,
    "status": "ready",
    "devices": ["e3t_zv300"],
    "reference": "https://github.com/earlynerd/second-sight",
    "source": "ODJI N3 SD-card OS findings (2026-12); earlynerd/second-sight (MIT)",
}


def get_plugin() -> N3Plugin:
    return N3Plugin()
