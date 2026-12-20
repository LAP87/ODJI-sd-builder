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
echo "HOST TESTS PASSED"
