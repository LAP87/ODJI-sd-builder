#!/system/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ODJI SD Builder contributors.
#
# Load the optional N3 runtime SELinux module from the SD-card ext4 tree.
# Runs as root/dji_services. Mounts the card read-only and never writes /system
# or the eMMC; only /dev tmpfs is used for the temporary mountpoint. The module
# files must carry security.selinux=u:object_r:system_file:s0 on the card.
#
# Usage: n3_selinux_load.sh status|enable|disable
set -u
if [ -n "${N3_SELINUX_TEST_PATH:-}" ]; then
    PATH="$N3_SELINUX_TEST_PATH"
else
    PATH="/system/bin:/system/xbin:/sbin:/vendor/bin:/bin"
fi
R="${N3_SELINUX_TEST_ROOT:-}"
MODE="${1:-status}"
DEVICE="@DEVICE@"
BUILD="@BUILD@"
ROOT_UUID="@ROOT_UUID@"
SUBTREE="@SUBTREE@"
MNT="$R/dev/n3_selinux_mnt"
mounted=0

cleanup() {
    if [ "$mounted" = 1 ]; then
        umount "$MNT" >/dev/null 2>&1 || true
        mounted=0
    fi
    rmdir "$MNT" >/dev/null 2>&1 || true
}
trap cleanup EXIT

enforce_mode() {
    if [ -n "$R" ] && [ -r "$R/sys/fs/selinux/enforce" ]; then
        v=$(cat "$R/sys/fs/selinux/enforce" 2>/dev/null | tr -d ' \r\n')
    else
        v=$(getenforce 2>/dev/null | tr 'A-Z' 'a-z' | tr -d ' \r\n')
        if [ "$v" != "permissive" ] && [ "$v" != "enforcing" ]; then
            v=$(cat "$R/sys/fs/selinux/enforce" 2>/dev/null | tr -d ' \r\n')
        fi
    fi
    case "$v" in
        0|permissive) echo Permissive ;;
        1|enforcing) echo Enforcing ;;
        *) echo unknown ;;
    esac
}

find_partition() {
    want="$1"
    # SD OS disables eMMC so the card is mmcblk0; a stock boot sees it as
    # mmcblk1. Match only the configured ext4 UUID, never a hardcoded node.
    for dev in "$R"/dev/block/mmcblk*p* "$R"/dev/mmcblk*p*; do
        [ -e "$dev" ] || continue
        info=$(blkid "$dev" 2>/dev/null || true)
        case "$info" in
            *"UUID=\"$want\""*) echo "${dev#$R}"; return 0 ;;
        esac
    done
    return 1
}

mount_card() {
    dev="$1"
    mkdir -p "$MNT" 2>/dev/null || return 1
    mount -t ext4 -o ro,noload,nosuid,nodev "$R$dev" "$MNT" >/dev/null 2>&1 || return 1
    mounted=1
    return 0
}

MODULE_PATH=""
find_module() {
    name="$1"
    MODULE_PATH=""
    if [ -n "${N3_SELINUX_MODULE_DIR:-}" ]; then
        if [ -f "${N3_SELINUX_MODULE_DIR}/$name" ]; then
            MODULE_PATH="${N3_SELINUX_MODULE_DIR}/$name"
            return 0
        fi
    fi
    # In the SD-card OS /data is N3ROOT's data tree on the card.
    if [ -f "$R/data/n3/runtime_selinux/$name" ]; then
        MODULE_PATH="$R/data/n3/runtime_selinux/$name"
        return 0
    fi
    if dev=$(find_partition "$ROOT_UUID"); then
        if mount_card "$dev"; then
            p="$MNT/$SUBTREE/data/n3/runtime_selinux/$name"
            if [ -f "$p" ]; then
                MODULE_PATH="$p"
                return 0
            fi
            umount "$MNT" >/dev/null 2>&1 || true
            mounted=0
        fi
    fi
    return 1
}

if [ "$(getprop ro.product.device 2>/dev/null || true)" != "$DEVICE" ] ||
   [ "$(getprop ro.build.version.incremental 2>/dev/null || true)" != "$BUILD" ]; then
    echo "unsupported target; expected $DEVICE build $BUILD" >&2
    exit 2
fi

case "$MODE" in
    status)
        echo "SELinux: $(enforce_mode)"
        exit 0
        ;;
    enable)
        ko="n3_selinux_permissive.ko"
        want="Permissive"
        ;;
    disable)
        ko="n3_selinux_enforcing.ko"
        want="Enforcing"
        ;;
    *)
        echo "usage: $0 status|enable|disable" >&2
        exit 2
        ;;
esac

if [ "$(enforce_mode)" = "$want" ]; then
    echo "SELinux: $want"
    exit 0
fi

if ! find_module "$ko"; then
    echo "module $ko not found on the SD card" >&2
    exit 1
fi
mod="$MODULE_PATH"

# The module returns -ECANCELED from init after changing the mode, so insmod
# always exits non-zero; the mode check below is the authority.
insmod_out=""
if command -v insmod >/dev/null 2>&1; then
    insmod_out=$(insmod "$mod" 2>&1 || true)
elif [ -x /bin/insmod ]; then
    insmod_out=$(/bin/insmod "$mod" 2>&1 || true)
elif [ -x /system/bin/insmod ]; then
    insmod_out=$(/system/bin/insmod "$mod" 2>&1 || true)
elif [ -x /system/bin/toybox ]; then
    insmod_out=$(/system/bin/toybox insmod "$mod" 2>&1 || true)
elif [ -x /system/xbin/busybox ]; then
    insmod_out=$(/system/xbin/busybox insmod "$mod" 2>&1 || true)
else
    echo "insmod not found" >&2
    exit 1
fi

mode=$(enforce_mode)
echo "SELinux: $mode"
if [ "$mode" != "$want" ]; then
    [ -n "$insmod_out" ] && echo "$insmod_out" >&2
    echo "runtime SELinux switch failed (expected $want)" >&2
    exit 1
fi
exit 0
