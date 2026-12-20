# Sourced by the N3 SD bootstrap before Android init reads vendor policy.
# Locates the unique N3VENDOR ext4 partition (stock vendor UUID) and mounts it ro.
vendor_device=
for vendor_node in "${root_partition%/*}"/*; do
    [ "$vendor_node" != "$root_partition" ] && [ -r "$vendor_node/partition" ] || continue
    "$bb" grep -qx 'PARTNAME=N3VENDOR' "$vendor_node/uevent" || continue
    [ -z "$vendor_device" ] || restart_stock N3_VENDOR_DUPLICATE
    vendor_device=$(partition_device "$vendor_node") || restart_stock N3_VENDOR_DEVICE_INVALID
    [ -b "$vendor_device" ] || restart_stock N3_VENDOR_DEVICE_INVALID
    IFS= read -r vendor_devnum < "$vendor_node/dev" || restart_stock N3_VENDOR_DEVICE_INVALID
done
[ -n "$vendor_device" ] || restart_stock N3_VENDOR_NOT_FOUND

vendor_identity=$("$bb" blkid "$vendor_device" 2>/dev/null) || restart_stock N3_VENDOR_INVALID
case "$vendor_identity" in
    *'LABEL="N3VENDOR"'*'UUID="'"$vendor_uuid"'"'*'TYPE="ext4"'*) ;;
    *) restart_stock N3_VENDOR_INVALID ;;
esac
"$bb" mount -t ext4 -o ro "$vendor_device" "$target/vendor" || restart_stock N3_VENDOR_MOUNT_FAILED
children="/vendor $children"
"$bb" awk -v dev="$vendor_devnum" -v target="$target/vendor" '
    $3 == dev && $4 == "/" && $5 == target && $6 ~ /^ro,/ && / - ext4 / { found=1 }
    END { exit !found }
' /proc/self/mountinfo || restart_stock N3_VENDOR_WRONG_DEVICE
