#!/system/bin/sh
# Generic ODJI SD-OS custom-OS handoff (runs in dji_services via n3_custom_os).
#
# The stock SD OS is always the base: every boot starts the stock UI and this
# script, which dispatches one loadable entry from /data/n3/os.d/<id>.sh when
# /data/n3/custom_os.selection names it. Missing, malformed or failing entries
# leave (or restore) the stock UI. Custom OSes are separate UIs and may write
# "stock" to the selection file and reboot to return to the stock SD OS.
#
# Host tests override N3ODJI_TEST_ROOT / N3ODJI_TEST_PATH / N3ODJI_SH; on device
# these variables are unset and the stock paths are used.
set -u
if [ -n "${N3ODJI_TEST_PATH:-}" ]; then
    PATH="$N3ODJI_TEST_PATH"
else
    PATH="/system/bin:/system/xbin:/vendor/bin"
fi
R="${N3ODJI_TEST_ROOT:-}"
SH="${N3ODJI_SH:-/system/bin/sh}"
LOG="$R/data/n3/custom_os_handoff.log"
SELECT="$R/data/n3/custom_os.selection"
OSD="$R/data/n3/os.d"
DISABLED="$R/data/n3/DISABLED"
BOOTMODE="$R/sys/devices/platform/soc/soc:bootmode/bootmode"
MODE="${1:-boot}"

log() { echo "[custom_os $(date +%T 2>/dev/null || echo boot)] $*" >> "$LOG" 2>/dev/null; }

restore_stock() {
    log "restoring stock UI"
    setprop dji.glasses_service 0 2>/dev/null || true
    sleep 1
    setprop dji.glasses_service 1 2>/dev/null || true
}

if [ -e "$DISABLED" ]; then
    log "disabled; staying stock"
    exit 0
fi
if [ "$(cat "$BOOTMODE" 2>/dev/null)" = "1" ]; then
    log "charger bootmode; staying stock"
    exit 0
fi
sel=$(sed -n '1p' "$SELECT" 2>/dev/null | tr -d '\r\n')
while [ "${sel# }" != "$sel" ]; do sel="${sel# }"; done
while [ "${sel% }" != "$sel" ]; do sel="${sel% }"; done
log "mode=$MODE selection=$sel"

case "$sel" in
    stock|none|"")
        exit 0
        ;;
esac
case "$sel" in
    *[!A-Za-z0-9._-]*|.*|*..*)
        log "invalid selection '$sel'; staying stock"
        exit 0
        ;;
esac
if [ "${#sel}" -gt 40 ]; then
    log "invalid selection length; staying stock"
    exit 0
fi
script="$OSD/$sel.sh"
if [ ! -f "$script" ] || [ -L "$script" ] || [ ! -r "$script" ]; then
    log "entry $sel missing; staying stock"
    exit 0
fi
log "starting custom OS $sel"
"$SH" "$script" start >> "$LOG" 2>&1
rc=$?
if [ "$rc" -ne 0 ]; then
    log "custom OS $sel failed rc=$rc"
    restore_stock
else
    log "custom OS $sel started"
fi
exit "$rc"
