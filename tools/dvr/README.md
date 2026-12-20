# DVR control tools

This directory contains the MIT-licensed on-device pieces for controlling the
stock DJI DVR (`NormalRecord`) on Goggles N3/G3. See
[`../../docs/DVR.md`](../../docs/DVR.md) for the solution design, host CLI
usage, build instructions and limitations.

- `odji-dvrctl.c` — standalone AArch64 helper that talks to the stock
  `RecorderService` through `libMediaRecorderClient.so` (`status`, `info`,
  `start`, `stop`, `record --seconds`, `fps`).
- `odji-dvr-hook.c` — optional `LD_PRELOAD` hook for `dji_glasses` that drives
  the existing `RecordManager` singleton via `/data/dji/odji_dvr.cmd` and
  writes `/data/dji/odji_dvr.status`, without replacing `RecordManager`'s
  media-server listener.
- `build.sh` — cross-compiles both with Android NDK clang (aarch64 API 28).
- `tests/` — host-only mock tests (`sh tests/run_host_test.sh`).

The reverse-engineering finding behind this is documented separately in
[`LAP87/OpenDJI`](https://github.com/LAP87/OpenDJI/blob/docs/n3-dvr-control/findings/mods-and-ui/n3-dvr-control.md).
