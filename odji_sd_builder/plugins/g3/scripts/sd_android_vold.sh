# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
# Sourced by the SD bootstrap after the verified G3ROOT mounts.
media_device=
for media_node in "${root_partition%/*}"/*; do
    [ "$media_node" != "$root_partition" ] && [ -r "$media_node/partition" ] || continue
    media_candidate=$(partition_device "$media_node") || continue
    [ -b "$media_candidate" ] || continue
    media_identity=$("$bb" blkid "$media_candidate" 2>/dev/null) || continue
    case "$media_identity" in
        *'LABEL="G3VIDEO"'*'TYPE="exfat"'*)
            [ -z "$media_device" ] || restart_stock SD_MEDIA_DUPLICATE
            media_device=$media_candidate ;;
    esac
done
[ -n "$media_device" ] || restart_stock SD_MEDIA_NOT_FOUND

"$bb" mkdir -p /dev/block/by-name || restart_stock SD_MEDIA_ALIAS_DIR_FAILED
media_alias=/dev/block/by-name/media
[ ! -e "$media_alias" ] && [ ! -L "$media_alias" ] || restart_stock SD_MEDIA_ALIAS_BUSY
"$bb" ln -s "$media_device" "$media_alias" || restart_stock SD_MEDIA_ALIAS_FAILED
[ -b "$media_alias" ] || restart_stock SD_MEDIA_ALIAS_INVALID

# Android sees the media policy through this temporary file mount.
/bin/sd-mount clone /g3-vold.fstab "$target/vendor/etc/fstab.e3t" || restart_stock SD_VOLD_FSTAB_FAILED
children="/vendor/etc/fstab.e3t $children"
report "SD_VOLD_MEDIA device=$media_device"
