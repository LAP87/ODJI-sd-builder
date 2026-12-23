# DVR control (solution)

`ODJI SD Builder` can control the goggles' stock DVR over ADB and record what
the panel shows (live video plus UI/OSD) to the SD card. The underlying finding
is documented separately in
[`LAP87/OpenDJI`](https://github.com/LAP87/OpenDJI/blob/docs/n3-dvr-control/findings/mods-and-ui/n3-dvr-control.md);
this document describes our implementation, usage and limitations.

## Components

| Piece | Purpose |
|---|---|
| `odji_sd_builder/dvr.py` + `odji-sd-builder dvr` | Host CLI: builds the argument list, pushes the helper, runs it over ADB and optionally pulls the finished clip. |
| `tools/dvr/odji-dvrctl.c` | On-device AArch64 helper: opens the stock recorder service via `libMediaRecorderClient.so` and exposes `status`, `info`, `start`, `stop`, `record --seconds N`, `fps`. |
| `tools/dvr/odji-dvr-hook.c` | Optional `LD_PRELOAD` hook for `dji_glasses`: uses the existing `RecordManager` singleton, watches `/data/dji/odji_dvr.cmd`, and writes `/data/dji/odji_dvr.status`. Does not displace the stock UI's media-server listener. |
| `tools/dvr/build.sh` | Cross-compiles both on-device pieces with Android NDK (aarch64, API 28). |
| `tools/dvr/tests/run_host_test.sh` | Host mock tests for both C tools (no device). |

No DJI binary or firmware is included. The helper dlopens the stock
`libMediaRecorderClient.so` already present on the goggles.

## Build

```sh
# NDK clang:
ANDROID_NDK_HOME=/path/to/android-ndk-r27c sh tools/dvr/build.sh
# or set CC=/path/to/aarch64-linux-android28-clang
```

Outputs (ignored by git): `tools/dvr/build/odji-dvrctl` and
`tools/dvr/build/odji-dvr-hook.so`.

## Host CLI

The CLI requires an explicit `--serial` so it never picks the wrong DJI device.
The helper is pushed to `/data/local/tmp/odji-dvrctl` and run on the device.

```sh
# read-only state
python3 -m odji_sd_builder.cli dvr status --serial N3SDADB
python3 -m odji_sd_builder.cli dvr info --serial N3SDADB --json

# record 5 seconds and pull the finished file to the host
python3 -m odji_sd_builder.cli dvr record --serial N3SDADB \
  --seconds 5 --pull ./clips

# start/stop separately (standalone helper caveat below)
python3 -m odji_sd_builder.cli dvr start --serial N3SDADB --fps 60000/1001
python3 -m odji_sd_builder.cli dvr stop --serial N3SDADB --pull ./clips
python3 -m odji_sd_builder.cli dvr fps --serial N3SDADB 50/1
```

`--helper PATH` or `$ODJI_DVRCTL` selects a different built helper. `--json`
returns the helper output, parsed status/path and pull result.

On the N3 and G3 38460 SD-OS permissive debug payloads, root ADB can run the
helper directly from `/data/local/tmp`; that is the currently live-validated
path. The helper's `NormalRecord` (id 0, the default) writes to
`/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_*.MOV` on N3 and pulls back through
the existing `/mnt/media_rw/sdcard0 -> emulated` alias. The G3 live test passed
an explicit `--path` on G3VIDEO (`/mnt/media_rw/emulated/...`). Never use
`--id 1` (`BackgroundRecord` targets internal eMMC storage).

## Important caveats

- **Listener replacement:** a standalone helper registers as the `client_gui`
  media-server listener, the same name stock `RecordManager` in `dji_glasses`
  uses. While it runs, and after it exits, the stock UI stops receiving recorder
  callbacks until `dji_glasses` is restarted (`setprop dji.glasses_service 0`,
  then `1`). For long-lived/UI integration use the hook below; for one-shot
  `record` commands a `dji_glasses` restart afterwards restores UI callbacks.
- **Enforcing / service domain:** stock and Enforcing systems restrict binder
  access to `u:r:dji_services:s0`. Run `odji-dvrctl` from `dji_services` (for
  example as a flat `/vendor` file through the existing service lane) or use
  the hook inside `dji_glasses`. Root ADB (`su:s0`) works on the permissive SD
  debug build, not on Enforcing stock.
- **Thumbnail encoder dependency:** stock `NormalRecord` requests a JPEG
  thumbnail and deletes the finished clip as incomplete if `/dev/hx280` is
  missing. On N3 SD-OS this exposed a module-order bug: `vc_encoder.ko` must
  load after `codec_pm.ko` (and `codec_*`), matching stock `product_config.sh`.
  `profiles/n3-29024.json` now uses that order; the fixed payload rootfs was
  staged to the test card.
- **Video only:** stock `recorder_cfg.json` has `IsVideoOnly: true`; clips are
  H.264 video without audio, captured from the LCDC writeback pipeline (the
  actual panel composition including OSD).
- **G3 teardown exit:** on the G3 SD OS the standalone helper printed its full
  status/record output and then exited `139` (SIGSEGV during teardown, after
  writing the final `idle`/`final_path` line); the recording itself completed
  and was verified. Treat `139` after `idle`/`final_path` on G3 as a teardown
  crash, not a failed recording.
- **G3:** the same stock recorder API/RecordManager symbols are present on
  G3 and standalone recording is live-verified on the G3 38460 permissive SD
  OS (see below); Enforcing stock still denies root ADB binder access to
  `RecorderService`, so use `dji_services` or the hook there. See the
  compatibility note in the finding and below.

## Hook integration (Raven / Tinkerglass / stock UI)

For a UI/mod that owns `dji_glasses` (for example Raven's hidden stock UI or a
Tinkerglass analog mod), preload `odji-dvr-hook.so` into `dji_glasses` and
pre-create the command/status files:

```sh
# as root ADB:
: > /data/dji/odji_dvr.cmd
: > /data/dji/odji_dvr.status
chmod 0666 /data/dji/odji_dvr.cmd /data/dji/odji_dvr.status
# start dji_glasses with LD_PRELOAD including the hook, e.g.:
#   /vendor/odji-dvr-hook.so (flat vendor_file, 0644 mode is fine for dlopen)
```

Then write one command per line to `/data/dji/odji_dvr.cmd`:
`start`, `stop`, `toggle`, `status`, `fps 60000/1001`, or `fps`. The hook
truncates the file after reading it, logs to logcat tag `ODJIDVR`, and writes
the latest state to `/data/dji/odji_dvr.status` (`cmd=`, `init=`, `state=`,
`id=`, `fps=`, `path=`). Environment overrides: `ODJI_DVR_CMD`,
`ODJI_DVR_STATUS`, `ODJI_DVR_KEY_FLAG`, `ODJI_DVR_OFF_FILE`,
`ODJI_DVR_DISABLE`. The optional key flag lets a short Rec&Cap press toggle
NormalRecord; a kill-switch file (`/data/dji/odji_dvr.off`) disables it.

## Current compatibility status

- **N3 (`e3t_zv300`, fw 01.00.0900/build 29024):** live-verified on permissive
  SD OS: stock DVR trigger, valid H.264 1920x1080 30 fps clip recorded from
  Neo 2 live video + OSD, host CLI pull verified; hook host mock tests pass.
- **G3 (`e3t_zv902`, 1600/38460):** live-verified on 2026-12-23 on the G3 SD
  OS (permissive debug build, root ADB): the same stock `RecorderService` /
  `libMediaRecorderClient.so` exported API and `RecordManager` symbols/offsets,
  with `/dev/hx280` and `test_record_client` present. `odji-dvrctl record
  --seconds 3 --path /mnt/media_rw/emulated/ODJI_DVR_38460_TEST.MOV` produced
  a 2,637,203-byte MOV; `ffprobe` verified MOV/MP4, H.264 High 1920x1080
  `yuv420p`, 3.48 s, 91 frames, `r_frame_rate=50/1`. The helper returned
  `rc 139` during teardown after printing `idle`/`final_path`; the recording
  itself completed and was verified. `MISC/dji_finfo.db` MD5 was unchanged
  before/after at record time, the test clip was removed afterwards, and
  stock `dji_glasses` was restarted because the standalone helper replaces
  the `client_gui` media-server listener. A stock Enforcing test confirmed
  the helper binary still loads and runs on G3, but root ADB (`su:s0`) is
  denied the binder service (`RecorderService unavailable (ret -1004)`),
  exactly the domain boundary described above; use `dji_services` or the hook
  there. Never use record id 1 (`BackgroundRecord` targets internal eMMC).
