# Sourced by the N3 SD bootstrap after the verified N3ROOT mounts.
# Finds the unique N3VIDEO exFAT partition, aliases it as media, and overlays N3 vold fstab.
media_device=
for media_node in "${root_partition%/*}"/*; do
    [ "$media_node" != "$root_partition" ] && [ -r "$media_node/partition" ] || continue
    media_candidate=$(partition_device "$media_node") || continue
    [ -b "$media_candidate" ] || continue
    media_identity=$("$bb" blkid "$media_candidate" 2>/dev/null) || continue
    case "$media_identity" in
        *'LABEL="N3VIDEO"'*'TYPE="exfat"'*)
            [ -z "$media_device" ] || restart_stock N3_MEDIA_DUPLICATE
            media_device=$media_candidate ;;
    esac
done
[ -n "$media_device" ] || restart_stock N3_MEDIA_NOT_FOUND

"$bb" mkdir -p /dev/block/by-name || restart_stock N3_MEDIA_ALIAS_DIR_FAILED
media_alias=/dev/block/by-name/media
[ ! -e "$media_alias" ] && [ ! -L "$media_alias" ] || restart_stock N3_MEDIA_ALIAS_BUSY
"$bb" ln -s "$media_device" "$media_alias" || restart_stock N3_MEDIA_ALIAS_FAILED
[ -b "$media_alias" ] || restart_stock N3_MEDIA_ALIAS_INVALID

# Android sees the N3 vold fstab (binds + media row -> N3VIDEO) through this temporary mount.
/bin/sd-mount clone /n3-vold.fstab "$target/vendor/etc/fstab.e3t" || restart_stock N3_VOLD_FSTAB_FAILED
children="/vendor/etc/fstab.e3t $children"
report "N3_MEDIA device=$media_device label=N3VIDEO"
