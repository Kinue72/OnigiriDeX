#!/usr/bin/env bash

# Try rebuilt APKs and JARs on a phone that already runs Onigiri, without packaging or flashing:
# they are bind-mounted over the installed ones, and a reboot takes everything back.

source "$SRC_DIR/scripts/utils/build_utils.sh" || exit 1

DEVICE_DIR="/data/local/tmp/onigiri-live"
READY_TIMEOUT=120

PRINT_USAGE()
{
    echo "Usage: live_push <path on the phone>[=<file here>]..." >&2
    echo "       live_push --undo" >&2
    echo " The file defaults to the one the last make_rom left in the work dir." >&2
    echo " Example: live_push /system/framework/services.jar /system_ext/priv-app/SystemUI/SystemUI.apk" >&2
    echo " With several phones connected, set ANDROID_SERIAL." >&2
}

# ADB <seconds> <arguments>...: an unreachable phone must not hold the caller up.
ADB()
{
    local SECONDS_MAX="$1"
    shift
    timeout "$SECONDS_MAX" adb "$@" < /dev/null
}

# ROOT <seconds> <command>: as root, in the mount namespace every process shares.
ROOT()
{
    if [ "$ADB_IS_ROOT" = true ]; then
        ADB "$1" shell "$2"
    else
        ADB "$1" shell "su -M -c '$2'"
    fi
}

UNDO=false
TARGETS=()
FILES=()
while [ "$#" != 0 ]; do
    case "$1" in
        --undo) UNDO=true;;
        /*.jar | /*.apk | /*.jar=* | /*.apk=*)
            TARGET="${1%%=*}"
            if [[ "$TARGET" =~ [^A-Za-z0-9_./-] || "$TARGET" == *..* ]]; then
                LOGE "Not a path this can mount over: $TARGET"
                exit 1
            fi
            if [[ "$1" == *=* ]]; then
                FILE="${1#*=}"
            elif [[ "$TARGET" == /system/* ]]; then
                FILE="$WORK_DIR/system$TARGET"
            else
                FILE="$WORK_DIR$TARGET"
            fi
            if [ ! -f "$FILE" ]; then
                LOGE "File not found: $FILE"
                exit 1
            fi
            TARGETS+=("$TARGET")
            FILES+=("$FILE")
            ;;
        *) PRINT_USAGE; exit 1;;
    esac
    shift
done
if $UNDO; then
    [ "${#TARGETS[@]}" = 0 ] || { PRINT_USAGE; exit 1; }
elif [ "${#TARGETS[@]}" = 0 ]; then
    PRINT_USAGE
    exit 1
fi

if ! MODEL="$(ADB 10 shell getprop ro.product.model)"; then
    LOGE "No phone answers adb (with several connected, set ANDROID_SERIAL)."
    exit 1
fi
if [ "$MODEL" != "$TARGET_MODEL" ]; then
    LOGE "The phone is a $MODEL, this build is for $TARGET_MODEL."
    exit 1
fi
ADB_IS_ROOT=false
[ "$(ADB 10 shell id -u)" = 0 ] && ADB_IS_ROOT=true
if [ "$(ROOT 10 "id -u")" != 0 ]; then
    LOGE "No root for adb: allow Shell in KernelSU."
    exit 1
fi

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

cat > "$STAGE/mount.sh" << 'EOF'
#!/system/bin/sh
# mount.sh undo | mount.sh <build> <path on the phone>...
D=/data/local/tmp/onigiri-live
mine() { awk '$4 ~ "/local/tmp/onigiri-live/" { print $5 }' /proc/self/mountinfo; }
mounted() { awk -v path="$1" '$5 == path { found = 1 } END { exit !found }' /proc/self/mountinfo; }
unmount_mine() { mine | while read -r path; do umount -l "$path"; done; }

if [ "$1" = undo ]; then
    [ -n "$(mine)" ] || { echo "nothing mounted"; exit 3; }
    unmount_mine
    setprop ctl.restart zygote
    exit 0
fi

BUILD=$D/$1
shift
for path in "$@"; do
    [ -f "$path" ] || { echo "not on this phone: $path"; exit 1; }
    # Someone else's test: unmounting it would change what they are looking at.
    if mounted "$path" && ! mine | grep -qxF "$path"; then
        echo "already mounted over by another test: $path"
        exit 1
    fi
done
# Several restarts in one boot have left SystemUI crash-looping.
BOOT=$(cat /proc/sys/kernel/random/boot_id)
COUNT=$(grep -cxF "$BOOT" $D/restarts 2>/dev/null)
[ "${COUNT:-0}" -lt 4 ] || echo "restarted ${COUNT} times since the last reboot: reboot if the phone misbehaves"
echo "$BOOT" >> $D/restarts

unmount_mine
: > $BUILD/empty-system
: > $BUILD/empty-app
chcon u:object_r:apex_art_data_file:s0 $BUILD/empty-system
chcon u:object_r:dalvikcache_data_file:s0 $BUILD/empty-app
for path in "$@"; do
    file=$BUILD/$(echo "${path#/}" | tr / @)
    chmod 644 "$file"
    chcon u:object_r:system_file:s0 "$file"
    mount --bind "$file" "$path" || { unmount_mine; echo "could not mount $path"; exit 1; }
    # ART aborts on code compiled from the file this replaces.
    name=$(echo "${path#/}" | tr / @)
    for code in /data/misc/apexdata/com.android.art/dalvik-cache/*/"$name"@classes.*; do
        [ ! -f "$code" ] || mount --bind $BUILD/empty-system "$code"
    done
    for code in /data/dalvik-cache/*/"$name"@classes.*; do
        [ ! -f "$code" ] || mount --bind $BUILD/empty-app "$code"
    done
done
for old in $D/build-*; do
    [ "$old" = "$BUILD" ] || rm -rf "$old"
done
setprop ctl.restart zygote
EOF

OLD_SERVER="$(ADB 10 shell pidof system_server)"
START="$SECONDS"
ADB 10 shell mkdir -p "$DEVICE_DIR" || exit 1
ADB 20 push "$STAGE/mount.sh" "$DEVICE_DIR/mount.sh" > /dev/null || exit 1
if $UNDO; then
    LOG "- Putting the installed files back"
    ROOT 30 "sh $DEVICE_DIR/mount.sh undo"
    RESULT="$?"
    [ "$RESULT" = 3 ] && exit 0
else
    BUILD="build-$(date +%s)"
    ADB 10 shell mkdir -p "$DEVICE_DIR/$BUILD" || exit 1
    for i in "${!TARGETS[@]}"; do
        LOG "- Pushing ${TARGETS[$i]}"
        NAME="${TARGETS[$i]#/}"
        ADB 300 push "${FILES[$i]}" "$DEVICE_DIR/$BUILD/${NAME//\//@}" > /dev/null || exit 1
    done
    ROOT 30 "sh $DEVICE_DIR/mount.sh $BUILD ${TARGETS[*]}"
    RESULT="$?"
fi
if [ "$RESULT" != 0 ]; then
    LOGE "The files were not installed."
    exit 1
fi

# adb itself drops for part of the restart, so each question is short and asked again.
LOG "- Waiting for Android to restart"
while :; do
    # shellcheck disable=SC2016
    STATE="$(ADB 5 shell 'echo "$(pidof system_server):$(pidof com.android.systemui):$(getprop init.svc.bootanim):$(am get-started-user-state 0 2> /dev/null)"' 2> /dev/null)"
    IFS=: read -r SERVER SYSTEMUI ANIMATION USER_STATE <<< "$STATE"
    if [ -n "$SERVER" ] && [ "$SERVER" != "$OLD_SERVER" ] && [ -n "$SYSTEMUI" ] &&
            [ "$ANIMATION" != running ] && [[ "$USER_STATE" == RUNNING_* ]]; then
        break
    fi
    if [ "$((SECONDS - START))" -ge "$READY_TIMEOUT" ]; then
        LOGE "Android is not back after ${READY_TIMEOUT}s. Run live_push --undo, or reboot the phone. Last crashes:"
        ADB 10 logcat -b crash -d -t 40 >&2
        exit 1
    fi
    sleep 1
done
LOG "- Ready after $((SECONDS - START))s"
