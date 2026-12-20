#!/system/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
set -eu
umask 077
unset LD_PRELOAD
export PATH=/system/bin:/system/xbin

worker=/vendor/natartos/sd-boot/g3_sd_boot
[ "$#" = 1 ] || exit 2
case "$1" in
    boot) exec "$worker" boot ;;
    arm) ;;
    *) exit 2 ;;
esac

if "$worker" arm 2>/dev/null; then exit 0; fi

# A child of the init-managed GUI would be killed with the service on cleanup.
# Natartos's independent GUI has its own supervisor and leaves that service stopped.
if [ "$(getprop init.svc.dji_glasses)" != stopped ]; then
    printf '%s\n' 'The SD boot worker needs a Natartos session outside the stock GUI service.' >&2
    exit 1
fi

"$worker" serve </dev/null >/dev/null 2>&1 &
for attempt in 1 2 3 4 5 6 7 8 9 10; do
    if "$worker" arm 2>/dev/null; then exit 0; fi
    sleep 0.1
done
printf '%s\n' 'The SD boot worker did not start.' >&2
exit 1
