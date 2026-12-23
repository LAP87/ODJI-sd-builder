#!/system/bin/sh
# Generic Goggles 2 (e3t_zv900) ODJI SD-OS custom-OS handoff script.
#
# Runs in dji_glasses (dji_domain) via g2_custom_os. Dispatches one loadable entry from
# /data/g2/os.d/<id>.sh when /data/g2/custom_os.selection names it. Missing,
# malformed or failing entries leave (or restore) the stock UI.
#
# Host tests override G2ODJI_TEST_ROOT / G2ODJI_TEST_PATH / G2ODJI_SH; on
# device these variables are unset and stock paths are used.
set -u
if [ -n "${G2ODJI_TEST_PATH:-}" ]; then
    PATH="$G2ODJI_TEST_PATH"
else
    PATH="/system/bin:/system/xbin:/vendor/bin"
fi
R="${G2ODJI_TEST_ROOT:-}"
SH="${G2ODJI_SH:-/system/bin/sh}"
LOG="$R/data/g2/custom_os_handoff.log"
SELECT="$R/data/g2/custom_os.selection"
OSD="$R/data/g2/os.d"
DISABLED="$R/data/g2/DISABLED"
BOOTMODE="$R/sys/devices/platform/soc/soc:bootmode/bootmode"
AMT_STATE="$R/data/dji/amt/state"
MODE="${1:-boot}"

mkdir -p "${LOG%/*}" 2>/dev/null || true
log() { echo "[g2_custom_os $(date +%T 2>/dev/null || echo boot)] $*" >> "$LOG" 2>/dev/null; }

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
# G2 has no soc:bootmode sysfs node on stock 19109; skip cleanly when absent.
if [ -f "$BOOTMODE" ] && [ "$(cat "$BOOTMODE" 2>/dev/null)" = "1" ]; then
    log "charger bootmode; staying stock"
    exit 0
fi
if [ -f "$AMT_STATE" ]; then
    amt=$(cat "$AMT_STATE" 2>/dev/null || true)
    case "$amt" in
        aging_test|aging_test_local|link|aging_test_full_cam)
            log "aging mode ($amt); staying stock"
            exit 0
            ;;
    esac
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
