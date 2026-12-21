#!/system/bin/sh
# N3 persistent SD-card OS autoboot launcher (dji_services, SELinux Enforcing).
#
# Started by the flat /vendor/n3sd_boot.rc service through /vendor/n3sd.so
# after the stock upgrade_test saved-command trigger loaded that rc. This
# script re-arms the /cache/upgrade_test trigger, waits for the stock UI to
# settle, verifies the SD N3ROOT payload, stops the stock clients, unmounts
# stock sdcard0, loads the normal kexec slot and executes kexec -c -e.
#
# Every failure leaves the stock boot running (exit 0) and restores any
# stopped clients / sdcard0. Never uses the crash/panic kexec slot.
#
# Host tests override N3SD_TEST_PATH / N3SD_TEST_ROOT / N3SD_LOG; on device
# these variables are unset and the stock paths are used.
set -u
if [ -n "${N3SD_TEST_PATH:-}" ]; then
    PATH="$N3SD_TEST_PATH"
else
    PATH="/system/bin:/system/xbin:/sbin:/vendor/bin"
fi
R="${N3SD_TEST_ROOT:-}"
MNT="$R/dev/n3root"
LOG="${N3SD_LOG:-$R/data/dji/n3sd_autoboot.log}"
SD_HOST="$R/sys/bus/platform/devices/f9304000.dwsd0/mmc_host"
ROOT_UUID="@ROOT_UUID@"
FIXTURE="@FIXTURE@"
BOOTDIR="$MNT/.n3-boot"
LOADED_FILE="$R/sys/kernel/kexec_loaded"
BOOT_ID_FILE="$R/proc/sys/kernel/random/boot_id"
MOUNTINFO="$R/proc/self/mountinfo"
BOOTMODE_FILE="$R/sys/devices/platform/soc/soc:bootmode/bootmode"
CACHE="$R/cache/upgrade_test"
TAG="$CACHE/upgrade_info"
BLOCK="$CACHE/UP_INFO_BLK_UP_TEST_SAVED_CMD"
OFF="$R/data/dji/n3sd_autoboot.off"
DRYRUN="$R/data/dji/n3sd_autoboot.dryrun"
LOCK="$R/data/dji/n3sd_autoboot.lock"
PAYLOAD='/system/bin/setprop ctl.loadrc /vendor/n3sd_boot.rc; /system/bin/setprop dji.n3sd.boot 1; : upgrade_test'
TAG_KEY='client_saved_cmd_size'

P1=dji.glasses_service
P2=dji.media_player
P3=dji.media_server
P4=dji.arhome_service
P5=dji.audio_service
P6=dji.gfsk_agent_service
P7=dji.sdrs_agent_service
P8=dji.wlm_service
P9=dji.lte_service

mounted=0
loaded=0
sdcard_unmounted=0
props_changed=0
lock_held=0
boot_id=$(cat "$BOOT_ID_FILE" 2>/dev/null || echo unknown)

mkdir -p "${LOG%/*}" "${LOCK%/*}" 2>/dev/null || true
say() { printf '%s %s\n' "$(date '+%F %T' 2>/dev/null || echo boot)" "$*" >>"$LOG" 2>/dev/null || true; }
size() { n=$(wc -c < "$1" 2>/dev/null || echo 0); echo "${n:-0}"; }

# Early-init devtmpfs exposes /dev/<part>; /dev/block/<part> symlinks appear
# only once ueventd has run. Resolve both forms instead of assuming the link.
partition_device() {
    name="${1##*/}"
    if [ -n "$R" ]; then
        for candidate in "/dev/$name" "/dev/block/$name"; do
            if [ -e "$R$candidate" ]; then
                printf '%s\n' "$candidate"
                return 0
            fi
        done
    else
        for candidate in "/dev/$name" "/dev/block/$name"; do
            if [ -b "$candidate" ]; then
                printf '%s\n' "$candidate"
                return 0
            fi
        done
    fi
    return 1
}

restore_prop() {
    # Restore only values that were non-empty before we changed them.
    if [ -n "$2" ]; then
        setprop "$1" "$2" >/dev/null 2>&1 || true
    fi
}

cleanup() {
    st=$?
    trap - EXIT
    now_boot=$(cat "$BOOT_ID_FILE" 2>/dev/null || echo unknown)
    if [ "$now_boot" = "$boot_id" ]; then
        if [ "$loaded" = 1 ]; then
            if kexec -c -u >/dev/null 2>&1 && [ "$(cat "$LOADED_FILE" 2>/dev/null || true)" = 0 ]; then
                say "cleanup: unloaded normal kexec slot"
            else
                say "WARNING: cleanup could not unload normal kexec slot"
            fi
            loaded=0
        fi
        if [ "$sdcard_unmounted" = 1 ]; then
            test_hal_storage -c '0 volume mount sdcard0' >/dev/null 2>&1 || true
            say "cleanup: requested sdcard0 remount"
            sdcard_unmounted=0
        fi
        if [ "$props_changed" = 1 ]; then
            restore_prop "$P1" "$V1"
            restore_prop "$P2" "$V2"
            restore_prop "$P3" "$V3"
            restore_prop "$P4" "$V4"
            restore_prop "$P5" "$V5"
            restore_prop "$P6" "$V6"
            restore_prop "$P7" "$V7"
            restore_prop "$P8" "$V8"
            restore_prop "$P9" "$V9"
            say "cleanup: restored stock service properties"
            props_changed=0
        fi
        if [ "$mounted" = 1 ]; then
            umount "$MNT" >/dev/null 2>&1 || true
            mounted=0
        fi
        rmdir "$MNT" >/dev/null 2>&1 || true
    fi
    if [ "$lock_held" = 1 ]; then
        rm -rf "$LOCK" 2>/dev/null || true
        lock_held=0
    fi
    exit "$st"
}
trap cleanup EXIT

fail_stock() {
    say "stock: $*"
    exit 0
}

is_kexec_loaded() {
    [ -f "$LOADED_FILE" ] || return 1
    [ "$(cat "$LOADED_FILE" 2>/dev/null || true)" = 1 ]
}

# ---- /cache/upgrade_test saved-command trigger -------------------------
# The stock upgrade_test loader consumes these two cache files once per boot
# and runs the saved command as root. Re-planting them here makes autoboot
# persist across boots without touching /system, /vendor/default.prop or env.
EXPECTED_TAG_TEXT=$(printf 'upgrade_tag:%s\nvalue:0x%x' "$TAG_KEY" "${#PAYLOAD}")
EXPECTED_TAG_BYTES=$((${#EXPECTED_TAG_TEXT} + 1))

block_is_ours_or_empty() {
    [ ! -e "$BLOCK" ] && [ ! -L "$BLOCK" ] && return 0
    [ -f "$BLOCK" ] && [ ! -L "$BLOCK" ] || return 1
    [ "$(size "$BLOCK")" = 0 ] && return 0
    [ -r "$BLOCK" ] || return 1
    [ "$(size "$BLOCK")" = "${#PAYLOAD}" ] || return 1
    [ "$(cat "$BLOCK" 2>/dev/null || true)" = "$PAYLOAD" ]
}

tag_is_ours_or_empty() {
    [ ! -e "$TAG" ] && [ ! -L "$TAG" ] && return 0
    [ -f "$TAG" ] && [ ! -L "$TAG" ] || return 1
    [ "$(size "$TAG")" = 0 ] && return 0
    [ -r "$TAG" ] || return 1
    [ "$(size "$TAG")" = "$EXPECTED_TAG_BYTES" ] || return 1
    [ "$(cat "$TAG" 2>/dev/null || true)" = "$EXPECTED_TAG_TEXT" ]
}

trigger_foreign() {
    if block_is_ours_or_empty && tag_is_ours_or_empty; then
        return 1
    fi
    return 0
}

trigger_value() {
    [ -r "$TAG" ] || return 1
    want="upgrade_tag:$TAG_KEY"
    nxt=0
    while IFS= read -r tl || [ -n "$tl" ]; do
        if [ "$nxt" = 1 ]; then
            nxt=0
            case "$tl" in
                value:*) printf '%s\n' "${tl#value:}"; return 0 ;;
            esac
        fi
        [ "$tl" = "$want" ] && nxt=1
    done < "$TAG"
    return 1
}

hexval() {
    hv_in=$1
    case "$hv_in" in 0x*|0X*) hv_in=${hv_in#0x}; hv_in=${hv_in#0X} ;; esac
    [ -n "$hv_in" ] || return 1
    hv_acc=0
    while [ -n "$hv_in" ]; do
        hv_ch=${hv_in%"${hv_in#?}"}; hv_in=${hv_in#?}
        case "$hv_ch" in
            [0-9]) hv_d=$hv_ch ;;
            a|A) hv_d=10 ;; b|B) hv_d=11 ;; c|C) hv_d=12 ;; d|D) hv_d=13 ;; e|E) hv_d=14 ;; f|F) hv_d=15 ;;
            *) return 1 ;;
        esac
        hv_acc=$((hv_acc * 16 + hv_d))
    done
    echo "$hv_acc"
}

trigger_present() {
    [ -f "$BLOCK" ] && [ -r "$BLOCK" ] && [ -r "$TAG" ] || return 1
    [ "$(size "$BLOCK")" = "${#PAYLOAD}" ] || return 1
    [ "$(cat "$BLOCK" 2>/dev/null || true)" = "$PAYLOAD" ] || return 1
    tv=$(trigger_value) || return 1
    hv=$(hexval "$tv") || return 1
    [ "$hv" = "${#PAYLOAD}" ]
}

trigger_plant() {
    TRIGGER_ERR=""
    case "$PAYLOAD" in *'
'*) TRIGGER_ERR="payload has a newline"; return 1 ;; esac
    ( umask 077; mkdir -p "$CACHE" ) 2>/dev/null || { TRIGGER_ERR="cannot create $CACHE"; return 1; }
    if trigger_foreign; then
        TRIGGER_ERR="foreign saved command pending in $CACHE; not overwriting"
        return 1
    fi
    tmpb="$BLOCK.tmp.$$"; tmpt="$TAG.tmp.$$"
    ( umask 077; printf '%s' "$PAYLOAD" > "$tmpb" ) 2>/dev/null || { rm -f "$tmpb"; TRIGGER_ERR="cannot write $BLOCK"; return 1; }
    sync
    mv -f "$tmpb" "$BLOCK" 2>/dev/null || { rm -f "$tmpb"; TRIGGER_ERR="cannot install $BLOCK"; return 1; }
    ( umask 077; printf 'upgrade_tag:%s\nvalue:0x%x\n' "$TAG_KEY" "${#PAYLOAD}" > "$tmpt" ) 2>/dev/null || { rm -f "$tmpt"; TRIGGER_ERR="cannot write $TAG"; return 1; }
    chmod 600 "$tmpt" 2>/dev/null || true
    sync
    mv -f "$tmpt" "$TAG" 2>/dev/null || { rm -f "$tmpt"; TRIGGER_ERR="cannot install $TAG"; return 1; }
    sync
    if ! trigger_present; then
        TRIGGER_ERR="trigger readback mismatch"
        trigger_remove
        return 1
    fi
    return 0
}

trigger_remove() {
    if trigger_foreign; then
        say "a foreign saved command is pending in $CACHE; left alone"
        return 0
    fi
    rm -f "$TAG" "$BLOCK" 2>/dev/null || true
    sync
}

# ---- lock --------------------------------------------------------------
take_lock() {
    old=$(cat "$LOCK/boot" 2>/dev/null || true)
    if [ -n "$old" ] && [ "$old" != "$boot_id" ]; then
        rm -rf "$LOCK" 2>/dev/null || true
    fi
    if mkdir "$LOCK" 2>/dev/null; then
        echo "$boot_id" > "$LOCK/boot" 2>/dev/null || true
        echo $$ > "$LOCK/pid" 2>/dev/null || true
        lock_held=1
        return 0
    fi
    lp=$(cat "$LOCK/pid" 2>/dev/null || true)
    if [ -n "$lp" ] && kill -0 "$lp" 2>/dev/null; then
        return 1
    fi
    rm -rf "$LOCK" 2>/dev/null || true
    if mkdir "$LOCK" 2>/dev/null; then
        echo "$boot_id" > "$LOCK/boot" 2>/dev/null || true
        echo $$ > "$LOCK/pid" 2>/dev/null || true
        lock_held=1
        return 0
    fi
    return 1
}

# ---- main --------------------------------------------------------------
say "start ctx=$(cat /proc/self/attr/current 2>/dev/null || echo unknown)"

if [ "$(getprop ro.product.device 2>/dev/null || true)" != "@DEVICE@" ] ||
   [ "$(getprop ro.build.version.incremental 2>/dev/null || true)" != "@BUILD@" ]; then
    fail_stock "unexpected stock device/build; not re-arming"
fi

# The stock upgrade_test process deletes its saved command files right after
# launching the background shell. Wait for that cleanup before planting the
# copy for the next boot, otherwise it can remove our fresh trigger.
sleep "${N3SD_REARM_SECS:-1}"

if [ -e "$OFF" ]; then
    say "disabled by $OFF; removing trigger"
    trigger_remove
    fail_stock "disabled by stock off marker"
fi

if ! trigger_plant; then
    fail_stock "could not re-arm trigger: $TRIGGER_ERR"
fi

if [ -f "$BOOTMODE_FILE" ] && [ "$(cat "$BOOTMODE_FILE" 2>/dev/null || true)" = "1" ]; then
    fail_stock "charger bootmode; trigger stays armed for next normal boot"
fi

if ! take_lock; then
    fail_stock "another autoboot launcher holds $LOCK"
fi

# Find the unique N3ROOT ext4 + N3VIDEO exfat on the SD controller.
root_dev=
video_count=0
round=0
while [ "$round" -lt 30 ]; do
    root_dev=
    video_count=0
    for node in "$SD_HOST"/mmc*/mmc*:*/block/mmcblk*/mmcblk*p*; do
        [ -r "$node/partition" ] || continue
        name="${node##*/}"
        dev=$(partition_device "$name") || continue
        info=$(blkid "$R$dev" 2>/dev/null) || continue
        is_root=0
        case "$info" in
            *"UUID=\"$ROOT_UUID\""*) is_root=1 ;;
        esac
        case "$info" in
            *'TYPE="ext4"'*) ;;
            *) is_root=0 ;;
        esac
        if [ "$is_root" = 1 ]; then
            [ -z "$root_dev" ] || fail_stock "duplicate N3ROOT UUID"
            root_dev="$dev"
        fi
        case "$info" in
            *'LABEL="N3VIDEO"'*'TYPE="exfat"'*) video_count=$((video_count + 1)) ;;
        esac
    done
    [ -n "$root_dev" ] && [ "$video_count" -eq 1 ] && break
    sleep 0.1
    round=$((round + 1))
done
[ -n "$root_dev" ] || fail_stock "N3ROOT UUID not found on SD"
[ "$video_count" -eq 1 ] || fail_stock "expected one N3VIDEO exfat partition"

mkdir -p "$MNT" >/dev/null 2>&1 || fail_stock "cannot create mountpoint"
mount -t ext4 -o ro,nosuid,nodev,noexec "$R$root_dev" "$MNT" >/dev/null 2>&1 ||
    fail_stock "mount N3ROOT failed"
mounted=1

[ -f "$MNT/n3-sd-proof" ] || fail_stock "missing fixture"
[ "$(cat "$MNT/n3-sd-proof" 2>/dev/null || true)" = "$FIXTURE" ] ||
    fail_stock "wrong fixture"
[ ! -e "$BOOTDIR/DISABLED" ] || fail_stock "disabled by card marker"

for f in Image retail-ram.dtb rootfs.cpio.gz bootargs root_uuid payload.sha256; do
    [ -f "$BOOTDIR/$f" ] || fail_stock "missing payload file: $f"
done
[ "$(cat "$BOOTDIR/root_uuid" 2>/dev/null || true)" = "$ROOT_UUID" ] ||
    fail_stock "payload root_uuid mismatch"
[ -s "$BOOTDIR/bootargs" ] || fail_stock "empty bootargs"
( cd "$BOOTDIR" && sha256sum -c payload.sha256 ) >/dev/null 2>&1 ||
    fail_stock "payload hash mismatch"
say "verified root=$root_dev fixture=ok payload=ok"

if [ -e "$DRYRUN" ]; then
    say "dryrun marker present; staying stock (trigger re-armed)"
    exit 0
fi

# Let stock userspace settle (and mark the stock boot successful) first.
n=0
while [ "$n" -lt 60 ]; do
    if [ "$(getprop init.svc.dji_glasses 2>/dev/null || true)" = "running" ] ||
       (command -v pidof >/dev/null 2>&1 && pidof dji_glasses >/dev/null 2>&1); then
        break
    fi
    sleep 1
    n=$((n + 1))
done
if ! { [ "$(getprop init.svc.dji_glasses 2>/dev/null || true)" = "running" ] ||
       (command -v pidof >/dev/null 2>&1 && pidof dji_glasses >/dev/null 2>&1); }; then
    fail_stock "no stock dji_glasses after 60s"
fi
sleep "${N3SD_SETTLE_SECS:-3}"
[ ! -e "$OFF" ] || { trigger_remove; fail_stock "disabled by $OFF"; }
[ ! -e "$BOOTDIR/DISABLED" ] || fail_stock "disabled by card marker"

V1=$(getprop "$P1" 2>/dev/null || true)
V2=$(getprop "$P2" 2>/dev/null || true)
V3=$(getprop "$P3" 2>/dev/null || true)
V4=$(getprop "$P4" 2>/dev/null || true)
V5=$(getprop "$P5" 2>/dev/null || true)
V6=$(getprop "$P6" 2>/dev/null || true)
V7=$(getprop "$P7" 2>/dev/null || true)
V8=$(getprop "$P8" 2>/dev/null || true)
V9=$(getprop "$P9" 2>/dev/null || true)

say "stopping stock display/media/audio/radio clients"
props_changed=1
for prop in "$P1" "$P2" "$P3" "$P4" "$P5" "$P6" "$P7" "$P8" "$P9"; do
    setprop "$prop" 0 >/dev/null 2>&1 || fail_stock "setprop $prop 0 failed"
done
for svc in dji_glasses dji_media_player dji_media_server dji_arhome dji_audio \
           dji_gfsk_agent dji_sdrs_agent dji_wlm dji_lte; do
    st=""
    i=0
    while [ "$i" -lt 25 ]; do
        st=$(getprop "init.svc.$svc" 2>/dev/null || true)
        case "$st" in
            stopped|'') break ;;
        esac
        sleep 0.2
        i=$((i + 1))
    done
    case "$st" in
        stopped|'') ;;
        *) fail_stock "service $svc did not stop (state=$st)" ;;
    esac
done
say "stock clients stopped"

if grep -q ' /mnt/media_rw/sdcard0 ' "$MOUNTINFO" 2>/dev/null; then
    say "unmounting stock sdcard0"
    test_hal_storage -c '0 volume unmount sdcard0' >/dev/null 2>&1 ||
        fail_stock "test_hal_storage unmount sdcard0 failed"
    sdcard_unmounted=1
    i=0
    while [ "$i" -lt 25 ]; do
        grep -q ' /mnt/media_rw/sdcard0 ' "$MOUNTINFO" 2>/dev/null || break
        sleep 0.2
        i=$((i + 1))
    done
    if grep -q ' /mnt/media_rw/sdcard0 ' "$MOUNTINFO" 2>/dev/null; then
        fail_stock "sdcard0 did not unmount"
    fi
fi

if is_kexec_loaded; then
    fail_stock "normal kexec slot already busy"
fi

kexec -c -l "$BOOTDIR/Image" \
    --dtb="$BOOTDIR/retail-ram.dtb" \
    --initrd="$BOOTDIR/rootfs.cpio.gz" \
    --append="$(cat "$BOOTDIR/bootargs")" \
    --mem-min=0x5000000 --mem-max=0x1dffffff >>"$LOG" 2>&1
rc=$?
if [ "$rc" -ne 0 ] || ! is_kexec_loaded; then
    if is_kexec_loaded; then kexec -c -u >>"$LOG" 2>&1 || true; fi
    fail_stock "kexec load failed rc=$rc"
fi
loaded=1
say "kexec payload loaded"

umount "$MNT" >/dev/null 2>&1 || fail_stock "umount N3ROOT failed"
mounted=0
rmdir "$MNT" >/dev/null 2>&1 || true
if ! trigger_plant; then
    fail_stock "could not re-arm trigger before switch: $TRIGGER_ERR"
fi
sync
say "executing kexec -e"
kexec -c -e >>"$LOG" 2>&1
rc=$?
say "kexec -e returned rc=$rc"
exit 0
