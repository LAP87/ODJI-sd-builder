# Contributing

- Never commit DJI binaries, firmware images, extracted rootfs files,
  decompiled code, keys or serial numbers.
- Profiles are data only: hashes, identity fields and declarative rules.
- Device-specific build logic belongs in a plugin; the core should remain
  firmware- and goggle-agnostic.
- Any third-party MIT code must keep its copyright/license notice and be
  recorded in `THIRD_PARTY_NOTICES.md`.
- Run `python3 -m odji_sd_builder.cli list-profiles` and validate changed
  profiles before committing.
