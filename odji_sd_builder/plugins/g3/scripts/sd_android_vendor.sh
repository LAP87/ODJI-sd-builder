# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
# Sourced by the SD bootstrap before Android init reads the vendor policy.
vendor_device=
for vendor_node in "${root_partition%/*}"/*; do
    [ "$vendor_node" != "$root_partition" ] && [ -r "$vendor_node/partition" ] || continue
    "$bb" grep -qx 'PARTNAME=G3VENDOR' "$vendor_node/uevent" || continue
    [ -z "$vendor_device" ] || restart_stock SD_VENDOR_DUPLICATE
    vendor_device=$(partition_device "$vendor_node") || restart_stock SD_VENDOR_DEVICE_INVALID
    [ -b "$vendor_device" ] || restart_stock SD_VENDOR_DEVICE_INVALID
    IFS= read -r vendor_devnum < "$vendor_node/dev" || restart_stock SD_VENDOR_DEVICE_INVALID
done
[ -n "$vendor_device" ] || restart_stock SD_VENDOR_NOT_FOUND

vendor_identity=$("$bb" blkid "$vendor_device" 2>/dev/null) || restart_stock SD_VENDOR_INVALID
case "$vendor_identity" in
    *'UUID="'"$vendor_uuid"'"'*'TYPE="ext4"'*) ;;
    *) restart_stock SD_VENDOR_INVALID ;;
esac
"$bb" mount -t ext4 -o ro "$vendor_device" "$target/vendor" || restart_stock SD_VENDOR_MOUNT_FAILED
children="/vendor $children"
"$bb" awk -v dev="$vendor_devnum" -v target="$target/vendor" '
    $3 == dev && $4 == "/" && $5 == target && $6 ~ /^ro,/ && / - ext4 / { found=1 }
    END { exit !found }
' /proc/self/mountinfo || restart_stock SD_VENDOR_WRONG_DEVICE
