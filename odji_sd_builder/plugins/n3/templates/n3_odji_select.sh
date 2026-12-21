#!/system/bin/sh
# Write the ODJI custom-OS selection on the stock SD OS; optional "reboot".
# usage: /data/n3/odji_select.sh <stock|id> [reboot]
set -u
if [ -n "${N3ODJI_TEST_PATH:-}" ]; then
    PATH="$N3ODJI_TEST_PATH"
fi
R="${N3ODJI_TEST_ROOT:-}"
SELECT="$R/data/n3/custom_os.selection"
sel="${1:-stock}"
case "$sel" in
    stock|none)
        ;;
    *)
        case "$sel" in
            *[!A-Za-z0-9._-]*|.*|*..*)
                echo "invalid selection: $sel" >&2
                exit 2
                ;;
        esac
        if [ "${#sel}" -gt 40 ]; then
            echo "invalid selection length" >&2
            exit 2
        fi
        ;;
esac
mkdir -p "${SELECT%/*}" 2>/dev/null || true
tmp="$SELECT.tmp"
printf '%s\n' "$sel" > "$tmp" || exit 1
mv "$tmp" "$SELECT" || exit 1
# Make the rename durable before an immediate reboot.
sync
if [ "${2:-}" = "reboot" ]; then
    reboot
fi
exit 0
