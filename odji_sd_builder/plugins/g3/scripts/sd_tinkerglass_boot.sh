#!/system/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
# Opt-in zero-bounce TinkerGlass boot handoff for Second Sight SD-OS.
# Replaces the stock dji.glasses_service=1 trigger in sdsvc.x:
#   - TinkerGlass absent, disarmed, or disabled -> sets dji.glasses_service=1 immediately.
#   - TinkerGlass armed -> loads /vendor/tinkerglass/boot.rc and starts tgd BEFORE stock
#     dji_glasses ever launches, eliminating tgd's 15s ui_settle_s restart bounce.
#   - Automatically uses native dji.tinkerglass.boot=1 once tgd checks /sys/fs/selinux/enforce
#     before /dev/mem; until then, starts `tinkerglass` (`tgd start`) + `tinkerglass_usbswitch`
#     (`tgd usb enter`) so full TinkerGlass USB mode works under kexec without sacrificing USB.
#   - Always falls back to dji.glasses_service=1 if tgd exits without starting dji_glasses.

state=/data/tinkerglass/state
[ -d "$state" ] || state=/data/vendor/tinkerglass/state

if [ -f /vendor/tinkerglass/boot.rc ] \
    && [ -x /vendor/tinkerglass/current/bin/tgd ] \
    && [ -f "$state/armed" ] \
    && [ ! -f "$state/disabled" ]; then
    /system/bin/setprop ctl.loadrc /vendor/tinkerglass/boot.rc
    if /system/xbin/busybox strings /vendor/tinkerglass/current/bin/tgd \
        | /system/bin/grep -Fq /sys/fs/selinux/enforce; then
        /system/bin/setprop dji.tinkerglass.boot 1
        svc=tinkerglass_boot
    else
        /system/bin/setprop ctl.start tinkerglass
        svc=tinkerglass
        case "x$(/system/bin/head -n 1 "$state/usb_mode" 2>/dev/null)" in
            xoff*) ;;
            *) /system/bin/setprop ctl.start tinkerglass_usbswitch ;;
        esac
    fi
    for i in 1 2 3 4 5 6; do
        /system/bin/sleep 1
        if [ "x$(/system/bin/getprop "init.svc.$svc")" = xrunning ] \
            && /system/xbin/busybox pidof dji_glasses >/dev/null 2>&1; then
            exit 0
        fi
    done
    [ "x$(/system/bin/getprop "init.svc.$svc")" = xrunning ] && exit 0
fi

/system/bin/setprop dji.glasses_service 1
