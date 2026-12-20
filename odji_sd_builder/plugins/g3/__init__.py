"""Goggles 3 (G3) plugin.

Reference implementation and build pins: earlynerd/second-sight (MIT).
See THIRD_PARTY_NOTICES.md. The builder engine port lives here; no firmware
files or DJI binaries are stored in this package.
"""

PLUGIN = {
    "name": "g3",
    "api_version": 1,
    "status": "scaffold",
    "devices": ["e3t_zv902"],
    "reference": "https://github.com/earlynerd/second-sight",
}
