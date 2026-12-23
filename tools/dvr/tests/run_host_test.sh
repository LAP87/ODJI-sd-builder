#!/bin/sh
# Host-side tests for odji-dvrctl and odji-dvr-hook using mock stock symbols.
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
OUT="${TMPDIR:-/tmp}/odji-dvr-test-$$"
mkdir -p "$OUT"
trap 'rm -rf "$OUT"' EXIT
CC="${CC:-cc}"

"$CC" -O2 -Wall -Wextra -o "$OUT/odji-dvrctl" "$ROOT/odji-dvrctl.c" -ldl
"$CC" -O2 -Wall -Wextra -fPIC -shared -o "$OUT/libMediaRecorderClient.so" \
    "$ROOT/tests/mock_media_recorder_client.c"
"$CC" -O2 -Wall -Wextra -fPIC -shared -o "$OUT/mock_rm.so" "$ROOT/tests/mock_rm.c"
"$CC" -O2 -Wall -Wextra -fPIC -shared -DMOCK_NO_GET_SET_ID -o "$OUT/mock_rm_g2.so" "$ROOT/tests/mock_rm.c"
"$CC" -O2 -Wall -Wextra -o "$OUT/fake_ui" "$ROOT/tests/fake_ui.c"
cp "$OUT/fake_ui" "$OUT/dji_glasses"
"$CC" -O2 -Wall -Wextra -fPIC -shared -o "$OUT/odji_dvr_hook_host.so" \
    "$ROOT/odji-dvr-hook.c" -ldl -lpthread

export LD_LIBRARY_PATH="$OUT"
export MOCK_LOG="$OUT/mock.log"
: > "$MOCK_LOG"

"$OUT/odji-dvrctl" status
"$OUT/odji-dvrctl" info
"$OUT/odji-dvrctl" record --seconds 0.2 --fps 60000/1001
"$OUT/odji-dvrctl" fps
"$OUT/odji-dvrctl" fps 50
"$OUT/odji-dvrctl" fps
grep -q 'create type=1' "$MOCK_LOG"
grep -q 'set id=0 fps=60000/1001' "$MOCK_LOG"
grep -q 'start id=0' "$MOCK_LOG"
grep -q 'stop id=0 state=3' "$MOCK_LOG"
if MOCK_START_RET=-1008 "$OUT/odji-dvrctl" start >"$OUT/fail.out" 2>&1; then
    echo "expected start failure" >&2; exit 1
fi
grep -q 'start failed: -1008' "$OUT/fail.out"

# Hook: fake UI process named dji_glasses with mock RecordManager symbols.
CMDF="$OUT/odji_dvr.cmd"
STATUSF="$OUT/odji_dvr.status"
LOG="$OUT/hook.log"
: > "$CMDF"
: > "$STATUSF"
rm -f "$LOG"
(
    cd "$OUT"
    ODJI_DVR_CMD="$CMDF" ODJI_DVR_STATUS="$STATUSF" \
    LD_PRELOAD="$OUT/mock_rm.so $OUT/odji_dvr_hook_host.so" \
    timeout 2.2 ./dji_glasses 2>"$LOG"
) &
PID=$!
sleep 0.25
printf 'status\n' > "$CMDF"; sleep 0.3
printf 'fps 60000/1001\n' > "$CMDF"; sleep 0.3
printf 'toggle\n' > "$CMDF"; sleep 0.3
grep -q 'state=3' "$STATUSF"
printf 'status\n' > "$CMDF"; sleep 0.3
printf 'toggle\n' > "$CMDF"; sleep 0.3
wait "$PID" || true
grep -q 'ODJIDVR I: loaded' "$LOG"
grep -q 'fps set 60000/1001 -> 0' "$LOG"
grep -q 'ODJIDVR I: toggle: start' "$LOG"
grep -q 'state=3 id=0 handle=0x1234 fps=60000/1001' "$LOG"
grep -q 'ODJIDVR I: toggle: stop' "$LOG"
grep -q 'cmd=toggle' "$STATUSF"
grep -q 'state=1' "$STATUSF"

# Hook key override: a short Rec&Cap press toggles while the flag exists.
mkdir -p "$OUT/key"
"$CC" -O2 -Wall -Wextra -o "$OUT/key/dji_glasses" "$ROOT/tests/key_ui.c" -ldl
KEY_CMD="$OUT/key/odji_dvr.cmd"
KEY_FLAG="$OUT/key/odji_dvr.key"
KEY_STATUS="$OUT/key/odji_dvr.status"
KEY_LOG="$OUT/key/key.log"
: > "$KEY_CMD"
: > "$KEY_FLAG"
: > "$KEY_STATUS"
rm -f "$KEY_LOG"
(
    cd "$OUT/key"
    ODJI_DVR_CMD="$KEY_CMD" ODJI_DVR_KEY_FLAG="$KEY_FLAG" \
    ODJI_DVR_STATUS="$KEY_STATUS" \
    LD_PRELOAD="$OUT/mock_rm.so $OUT/odji_dvr_hook_host.so" \
    timeout 2 ./dji_glasses 2>"$KEY_LOG"
) || true
grep -q 'MOCK_RM start' "$KEY_LOG"
grep -q 'toggle: start (state=1) -> 0' "$KEY_LOG"
grep -q 'MOCK_RM stop' "$KEY_LOG"
grep -q 'toggle: stop (state=3) -> 0' "$KEY_LOG"
grep -q 'KEY_TEST done' "$KEY_LOG"

# G2 336-byte ABI pass: venc at +0x4c, path at +0x50 in both dvrctl and hook.
G2_LOG="$OUT/g2_mock.log"
: > "$G2_LOG"
MOCK_LOG="$G2_LOG" MOCK_ABI=g2 ODJI_DVR_ABI=g2 "$OUT/odji-dvrctl" info > "$OUT/g2_info.out"
grep -q 'venc_type=7' "$OUT/g2_info.out"
MOCK_LOG="$G2_LOG" MOCK_ABI=g2 ODJI_DVR_ABI=g2 "$OUT/odji-dvrctl" record --seconds 0.2 --path "/mnt/media_rw/sdcard0/g2_test.mp4" > "$OUT/g2_rec.out"
grep -q 'set id=0 path=/mnt/media_rw/sdcard0/g2_test.mp4' "$G2_LOG"
grep -q 'path=/mnt/media_rw/sdcard0/g2_test.mp4' "$OUT/g2_rec.out"

G2_CMDF="$OUT/g2_odji_dvr.cmd"
G2_STATUSF="$OUT/g2_odji_dvr.status"
G2_HLOG="$OUT/g2_hook.log"
: > "$G2_CMDF"
: > "$G2_STATUSF"
rm -f "$G2_HLOG"
(
    cd "$OUT"
    MOCK_ABI=g2 ODJI_DVR_ABI=g2 \
    ODJI_DVR_CMD="$G2_CMDF" ODJI_DVR_STATUS="$G2_STATUSF" \
    LD_PRELOAD="$OUT/mock_rm_g2.so $OUT/odji_dvr_hook_host.so" \
    timeout 1.6 ./dji_glasses 2>"$G2_HLOG"
) &
G2_PID=$!
sleep 0.25
printf 'toggle\n' > "$G2_CMDF"; sleep 0.3
printf 'status\n' > "$G2_CMDF"; sleep 0.3
wait "$G2_PID" || true
grep -q 'state=3' "$G2_STATUSF"
grep -q 'path=/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0001.MP4' "$G2_STATUSF"
grep -q 'MOCK_RM start id=0' "$G2_HLOG"

# G2 safety: no get/set record-id symbols and raw id initialized to 1
# (BackgroundRecord/eMMC) -> hook must refuse start and never call mock start.
G2_BAD_CMD="$OUT/g2_bad_odji_dvr.cmd"
G2_BAD_STATUS="$OUT/g2_bad_odji_dvr.status"
G2_BAD_LOG="$OUT/g2_bad_hook.log"
: > "$G2_BAD_CMD"
: > "$G2_BAD_STATUS"
rm -f "$G2_BAD_LOG"
(
    cd "$OUT"
    MOCK_ABI=g2 ODJI_DVR_ABI=g2 MOCK_RM_INIT_ID=1 \
    ODJI_DVR_CMD="$G2_BAD_CMD" ODJI_DVR_STATUS="$G2_BAD_STATUS" \
    LD_PRELOAD="$OUT/mock_rm_g2.so $OUT/odji_dvr_hook_host.so" \
    timeout 1.4 ./dji_glasses 2>"$G2_BAD_LOG"
) &
G2_BAD_PID=$!
sleep 0.25
printf 'start\n' > "$G2_BAD_CMD"; sleep 0.3
printf 'status\n' > "$G2_BAD_CMD"; sleep 0.3
wait "$G2_BAD_PID" || true
grep -q 'refusing start: record id is 1' "$G2_BAD_LOG"
if grep -q 'MOCK_RM start' "$G2_BAD_LOG"; then
    echo "G2 non-zero id must not start" >&2; exit 1
fi
grep -q 'state=1' "$G2_BAD_STATUS"
grep -q 'id=1' "$G2_BAD_STATUS"

# G2 key override with no get/set id symbols (raw id 0): short press toggles.
G2_KEY="$OUT/g2_key"
mkdir -p "$G2_KEY"
"$CC" -O2 -Wall -Wextra -o "$G2_KEY/dji_glasses" "$ROOT/tests/key_ui.c" -ldl
G2_KEY_CMD="$G2_KEY/odji_dvr.cmd"
G2_KEY_FLAG="$G2_KEY/odji_dvr.key"
G2_KEY_STATUS="$G2_KEY/odji_dvr.status"
G2_KEY_LOG="$G2_KEY/key.log"
: > "$G2_KEY_CMD"
: > "$G2_KEY_FLAG"
: > "$G2_KEY_STATUS"
rm -f "$G2_KEY_LOG"
(
    cd "$G2_KEY"
    MOCK_ABI=g2 ODJI_DVR_ABI=g2 \
    ODJI_DVR_CMD="$G2_KEY_CMD" ODJI_DVR_KEY_FLAG="$G2_KEY_FLAG" \
    ODJI_DVR_STATUS="$G2_KEY_STATUS" \
    LD_PRELOAD="$OUT/mock_rm_g2.so $OUT/odji_dvr_hook_host.so" \
    timeout 2 ./dji_glasses 2>"$G2_KEY_LOG"
) || true
grep -q 'MOCK_RM start id=0' "$G2_KEY_LOG"
grep -q 'toggle: start (state=1) -> 0' "$G2_KEY_LOG"
grep -q 'MOCK_RM stop' "$G2_KEY_LOG"
grep -q 'KEY_TEST done' "$G2_KEY_LOG"
echo "HOST TESTS PASSED"
