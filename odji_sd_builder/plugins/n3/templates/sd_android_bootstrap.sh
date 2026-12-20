#!/bin/busybox sh

bb=/bin/busybox
uuid=@ROOT_UUID@
card=/n3card
readonly=/n3readonly
target=/newroot
card_mounted=0
readonly_mounted=0
root_mounted=0
children=

report() {
    printf '<3>N3_DJI_SD attempt=@ATTEMPT@ %s\n' "$*" > /dev/kmsg
}

restart_stock() {
    report "$1"
    for child in $children; do
        "$bb" umount "$target$child"
    done
    [ "$root_mounted" = 0 ] || "$bb" umount "$target"
    [ "$readonly_mounted" = 0 ] || "$bb" umount "$readonly"
    [ "$card_mounted" = 0 ] || "$bb" umount "$card"
    "$bb" reboot -f
    while :; do "$bb" sleep 1; done
}

@PARTITION_DEVICE@

mount_is() {
    "$bb" awk -v dev="$devnum" -v mountroot="$1" -v path="$2" -v flags="$3" '
        $3 == dev && $4 == mountroot && $5 == path && index($0, " - ext4 ") {
            n = split(flags, need, ",")
            opts = "," $6 ","
            ok = 1
            for (i = 1; i <= n; i++) if (!index(opts, "," need[i] ",")) ok = 0
        }
        END { exit !ok }
    ' /proc/self/mountinfo
}

require_emmc_absent() {
    [ ! -e /sys/bus/platform/devices/f9300000.dwmmc0 ] || restart_stock EMMC_CONTROLLER_PRESENT
    [ ! -e /sys/devices/platform/soc/f0000000.ahb/f9300000.dwmmc0 ] || restart_stock EMMC_CONTROLLER_PRESENT
    for disk in /sys/class/block/mmcblk*; do
        [ -e "$disk" ] || continue
        case "${disk##*/}" in
            *boot[0-9]*|*rpmb*) restart_stock EMMC_BLOCK_DEVICE_PRESENT ;;
        esac
        [ -r "$disk/device/type" ] || continue
        IFS= read -r kind < "$disk/device/type"
        [ "$kind" != MMC ] || restart_stock EMMC_BLOCK_DEVICE_PRESENT
    done
}

"$bb" mount -t devtmpfs devtmpfs /dev || restart_stock DEVTMPFS_FAILED
"$bb" mount -t proc proc /proc || restart_stock PROC_FAILED
"$bb" mount -t sysfs sysfs /sys || restart_stock SYSFS_FAILED
IFS= read -r cmdline < /proc/cmdline
case " $cmdline " in
    *' androidboot.init_rc=/sdsvc.x '*) ;;
    *) restart_stock INIT_PROFILE_MISSING ;;
esac

device=
for round in 1 2 3 4 5 6; do
    require_emmc_absent
    for disk in /sys/class/block/mmcblk*; do
        [ -r "$disk/device/type" ] || continue
        IFS= read -r kind < "$disk/device/type"
        [ "$kind" = SD ] || continue
        for part in "$disk"/mmcblk*p*; do
            [ -r "$part/partition" ] && [ -r "$part/dev" ] || continue
            node=$(partition_device "$part") || continue
            [ -b "$node" ] || continue
            identifier=$("$bb" blkid "$node" 2>/dev/null) || continue
            case "$identifier" in
                *"UUID=\"$uuid\""*"TYPE=\"ext4\""*)
                    [ -z "$device" ] || restart_stock DUPLICATE_SD_UUID
                    device=$node
                    IFS= read -r devnum < "$part/dev"
                    ;;
            esac
        done
    done
    [ -z "$device" ] || break
    "$bb" sleep 1
done
[ -n "$device" ] || restart_stock N3ROOT_NOT_FOUND

root=$card/.n3-android-29024
fstab=$root/vendor/etc/fstab.e3t
early_mount_rc=$root/system/etc/mount/init.mount.rc
profile_rc=$root/sdsvc.x
"$bb" mount -t ext4 -o ro,noload,nodev "$device" "$card" || restart_stock N3ROOT_READ_ONLY_FAILED
card_mounted=1
mount_is / "$card" ro,nodev || restart_stock N3ROOT_WRONG_DEVICE
[ "$("$bb" cat "$card/n3-sd-proof")" = '@FIXTURE_ID@' ] || restart_stock N3ROOT_WRONG_FIXTURE
for path in "$root" "$root/system" "$root/system/etc" "$root/system/etc/mount" \
            "$root/vendor" "$root/vendor/etc" "$root/cali" "$root/factory_data" \
            "$root/data" "$root/cache" "$root/blackbox" "$root/sbin"; do
    [ -d "$path" ] && [ ! -L "$path" ] || restart_stock N3ROOT_WRONG_TREE
done
for path in "$root/init" "$root/init.rc" "$root/init.devtmpfs.rc" "$root/init.environ.rc" \
            "$profile_rc" "$fstab" "$early_mount_rc"; do
    [ -f "$path" ] && [ ! -L "$path" ] || restart_stock N3ROOT_WRONG_TREE
done
for path in "$root/file_fstab_a" "$root/file_fstab_b" "$root/init_part"; do
    [ ! -e "$path" ] && [ ! -L "$path" ] || restart_stock STOCK_FIRST_STAGE_FILE_PRESENT
done
printf '%s  %s\n' '@INIT_HASH@' "$root/init" \
    '@INIT_RC_HASH@' "$root/init.rc" \
    '@INIT_DEVTMPFS_HASH@' "$root/init.devtmpfs.rc" \
    '@INIT_ENVIRON_HASH@' "$root/init.environ.rc" \
    '@RC_HASH@' "$profile_rc" \
    '@FSTAB_HASH@' "$fstab" |
    "$bb" sha256sum -c - >/dev/null || restart_stock N3ROOT_CODE_MISMATCH
printf '%s  %s\n' '@EARLY_MOUNT_RC_HASH@' "$early_mount_rc" |
    "$bb" sha256sum -c - >/dev/null || restart_stock N3ROOT_EARLY_MOUNT_RULES_MISMATCH
printf '%s  %s\n' '@DJI_JSON_HASH@' "$root/system/etc/dji.json" |
    "$bb" sha256sum -c - >/dev/null || restart_stock N3_STOCK_DJI_JSON_MISMATCH
[ -d "$root/system/lib/modules" ] && [ ! -L "$root/system/lib/modules" ] &&
    [ ! -L "$root/system/lib" ] || restart_stock N3_MODULE_DIR_INVALID
[ ! -L "$root/data/media" ] && { [ ! -e "$root/data/media" ] || [ -d "$root/data/media" ]; } ||
    restart_stock N3_MEDIA_TARGET_INVALID
for module in @MODULE_PATHS@; do
    [ -f "$root/$module" ] && [ ! -L "$root/$module" ] || restart_stock N3_MODULE_MISSING
done
( cd "$root" && "$bb" sha256sum -c - <<'N3_MODULE_HASHES'
@MODULE_HASHES@N3_MODULE_HASHES
) >/dev/null || restart_stock N3_MODULE_HASH_MISMATCH
"$bb" umount "$card" || restart_stock N3ROOT_UNMOUNT_FAILED
card_mounted=0

require_emmc_absent
"$bb" mount -t ext4 -o rw,nosuid,nodev "$device" "$card" || restart_stock N3ROOT_WRITABLE_FAILED
card_mounted=1
case "$device" in *p2) bootdev="${device%p2}p1" ;; *) bootdev= ;; esac
/n3dm "$bootdev" "$root/data/dji/raw/factory_raw.img" "$root/data/dji/raw/cali_raw1.img" >/dev/kmsg 2>&1 || report N3DM_FAILED
/bin/sd-mount private "$card" || restart_stock N3ROOT_PROPAGATION_FAILED
mount_is / "$card" rw,nosuid,nodev || restart_stock N3ROOT_WRONG_DEVICE
/bin/sd-mount readonly "$device" "$readonly" || restart_stock N3ROOT_READ_ONLY_VIEW_FAILED
readonly_mounted=1
mount_is / "$readonly" ro,nodev || restart_stock N3ROOT_WRONG_DEVICE
/bin/sd-mount clone "$readonly/.n3-android-29024" "$target" || restart_stock SD_ROOT_BIND_FAILED
root_mounted=1
mount_is /.n3-android-29024 "$target" ro,nodev || restart_stock SD_ROOT_WRONG_DEVICE

while read -r from to type options fs_mgr; do
    case "$from" in ''|\#*) continue ;; esac
    [ "$from" = "$to" ] && [ "$type" = none ] && [ "$options" = bind,rw,nosuid,nodev ] &&
        [ "$fs_mgr" = defaults ] || restart_stock SD_FSTAB_INVALID
    case "$to" in /data|/cache|/blackbox) ;; *) restart_stock SD_FSTAB_INVALID ;; esac
    [ -d "$root$from" ] && [ ! -L "$root$from" ] || restart_stock SD_MOUNTPOINT_INVALID
    /bin/sd-mount clone "$root$from" "$target$to" || restart_stock SD_WRITABLE_BIND_FAILED
    children="$to $children"
    mount_is "/.n3-android-29024$from" "$target$to" rw,nosuid,nodev || restart_stock SD_WRITABLE_WRONG_DEVICE
done < "$fstab"
while read -r from to type options fs_mgr; do
    [ "$from" = "$to" ] && [ "$type" = none ] && [ "$options" = bind,rw,nosuid,nodev ] &&
        [ "$fs_mgr" = defaults ] || restart_stock SD_FSTAB_INVALID
    [ -d "$root$from" ] && [ ! -L "$root$from" ] || restart_stock SD_MOUNTPOINT_INVALID
    /bin/sd-mount clone "$root$from" "$target$to" || restart_stock SD_WRITABLE_BIND_FAILED
    children="$to $children"
    mount_is "/.n3-android-29024$from" "$target$to" rw,nosuid,nodev || restart_stock SD_WRITABLE_WRONG_DEVICE
done <<N3_SD_EXTRA_MOUNTS
/cali /cali none bind,rw,nosuid,nodev defaults
/factory_data /factory_data none bind,rw,nosuid,nodev defaults
N3_SD_EXTRA_MOUNTS
[ "$children" = '/factory_data /cali /blackbox /cache /data ' ] || restart_stock SD_FSTAB_MOUNTS_MISSING

root_partition=$("$bb" readlink -f "/sys/dev/block/$devnum") || restart_stock SD_ROOT_PARTITION_UNKNOWN
vendor_uuid=@VENDOR_UUID@
. /bin/sd-vendor-setup
. /bin/sd-vold-setup
[ ! -L "$target/system/etc/media_storage_conf.json" ] || restart_stock N3_DVR_CONFIG_LINK
printf '%s  %s\n' '@STORAGE_JSON_HASH@' "$target/system/etc/media_storage_conf.json" |
    "$bb" sha256sum -c - >/dev/null || restart_stock N3_DVR_STOCK_CONFIG_MISMATCH
/bin/sd-mount clone /n3-media_storage_conf.json "$target/system/etc/media_storage_conf.json" ||
    restart_stock N3_DVR_CONFIG_MOUNT_FAILED
children="/system/etc/media_storage_conf.json $children"
/bin/sd-mount clone /n3-sdsvc.x "$target/sdsvc.x" ||
    restart_stock N3_DVR_INIT_MOUNT_FAILED
children="/sdsvc.x $children"
/bin/sd-mount clone /n3-plat_file_contexts "$target/system/etc/selinux/plat_file_contexts" ||
    restart_stock N3_SELINUX_FILE_CONTEXTS_MOUNT_FAILED
children="/system/etc/selinux/plat_file_contexts $children"
require_emmc_absent
"$bb" umount "$readonly" || restart_stock N3ROOT_READ_ONLY_UNMOUNT_FAILED
readonly_mounted=0
"$bb" umount "$card" || restart_stock N3ROOT_BACKING_UNMOUNT_FAILED
card_mounted=0

report "SWITCH_ROOT device=$device uuid=$uuid system=ro vendor=ro data=sd cache=sd blackbox=sd cali=sd factory_data=sd media=N3VIDEO emmc=absent"
"$bb" umount /proc || restart_stock PROC_UNMOUNT_FAILED
"$bb" umount /sys || restart_stock SYSFS_UNMOUNT_FAILED
"$bb" umount /dev || restart_stock DEVTMPFS_UNMOUNT_FAILED
exec "$bb" switch_root "$target" /init
