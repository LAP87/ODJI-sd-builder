partition_device() {
    name=${1##*/}
    while IFS= read -r property; do
        case "$property" in
            "DEVNAME=$name"|"DEVNAME=block/$name")
                printf '/dev/%s\n' "${property#DEVNAME=}"
                return 0
                ;;
        esac
    done < "$1/uevent"
    return 1
}
