#!/system/bin/sh
# Installs an over-the-air update for Software update (Settings > Onigiri Software), which checks
# update.json itself (moe.foss.onigiri.update.Updates in SecSettings). When the user confirms, it
# writes what to get to a file, one "<url> <size> <sha256>" per line, and sets
# sys.onigiri.update.list to its path, then sys.onigiri.update=install, and onigiri-update.rc runs
# this as root. Several lines are the parts of one package: a complete build is bigger than GitHub
# lets one file be. An absolute path instead of a URL is a package from storage that Settings
# copied into its own files; it is moved, not downloaded.
#
# Everything stays on /data, which recovery can't read (it is encrypted, and /cache is too small
# for a complete build). uncrypt solves that the way it does for Android's own updates: it rewrites
# the package in place, unencrypted, and leaves a list of the blocks it occupies in /cache.
#
# Progress: sys.onigiri.update.state (downloading, ready, verifying, restarting or failed) and
# sys.onigiri.update.progress (KiB so far; this shell counts in 32 bits). A package in parts takes
# a while to download, so it waits at ready until Settings sets sys.onigiri.update.restart. What a
# failure or a restart leaves is kept (sys.onigiri.update.saved, in KiB) and the next install of the
# same files goes on from there; sys.onigiri.update=cancel stops and deletes it. With
# sys.onigiri.update.interface set it downloads over that network only.
#
# "onigiri-update.sh clean", at every boot, removes what an installed update left behind.

DIR=/data/ota_package/onigiri
PACKAGE="$DIR/update.zip"
MAP=/cache/recovery/block.map
MISC=/dev/block/bootdevice/by-name/misc

saved() { setprop sys.onigiri.update.saved "$([ -s "$DIR/0" ] && du -sk "$DIR" | cut -f 1)"; }

if [ "$1" = clean ]; then
    # Settings' copy of a picked file stays when Settings is killed before the install is confirmed.
    rm -f "$MAP" /cache/update.zip /data/user_de/0/com.android.settings/files/update.zip
    # A download that can still go on has its list; nobody has come back to one that is a week old.
    [ -f "$DIR/list" ] && [ -z "$(find "$DIR/list" -mtime +7)" ] || rm -rf "$DIR"
    saved
    exit 0
fi

state() { setprop sys.onigiri.update.state "$1"; }
# Settings may not be running: its receiver tells the user.
tell()
{
    am broadcast --user 0 -a "moe.foss.onigiri.update.$1" \
        -n com.android.settings/moe.foss.onigiri.update.UpdateReceiver > /dev/null
}
fail() { state failed; tell FAILED; exit 1; }
size() { stat -c %s "$1" 2> /dev/null || echo 0; }
# Keeps the phone from sleeping with its screen off, for a time in ns: the kernel drops a wake lock
# without one after half a second.
awake() { echo "onigiri-update $1" > /sys/power/wake_lock; }
trap 'saved; setprop sys.onigiri.update ""' EXIT

# download <url> <size> <file>: goes on where the file ends, and through lost connections. It gives
# up after half an hour without a network, when the server refuses three times (curl's 22) or when
# the storage is full (23).
download()
{
    local BEFORE CURL STATUS TRIES=0
    until BEFORE="$(size "$3")"; [ "$BEFORE" = "$2" ]; do
        [ "$TRIES" = 0 ] || sleep 15
        curl -fsSL ${INTERFACE:+--interface "$INTERFACE"} -C - --connect-timeout 20 --speed-limit 1000 --speed-time 60 -o "$3" "$1" &
        CURL=$!
        while kill -0 "$CURL" 2> /dev/null; do
            awake 60000000000
            setprop sys.onigiri.update.progress "$(du -sk "$DIR" | cut -f 1)"
            sleep 1
        done
        wait "$CURL"
        STATUS=$?
        if [ "$STATUS" = 23 ]; then
            return 1
        elif [ "$(size "$3")" != "$BEFORE" ]; then
            TRIES=0
        elif [ "$STATUS" = 22 ]; then
            TRIES=$((TRIES + 40))
        else
            TRIES=$((TRIES + 1))
        fi
        [ "$TRIES" -lt 120 ] || return 1
    done
}

[ "$(getprop sys.onigiri.update)" = install ] || exit 0
# If this gets killed, onigiri-update.rc clears it.
setprop sys.onigiri.update running
LIST="$(getprop sys.onigiri.update.list)"
INTERFACE="$(getprop sys.onigiri.update.interface)"
[ -s "$LIST" ] || fail

if ! cmp -s "$LIST" "$DIR/list"; then
    rm -rf "$DIR"
    mkdir -p "$DIR" && cp "$LIST" "$DIR/list" || fail
fi
touch "$DIR/list"
setprop sys.onigiri.update.progress "$(du -sk "$DIR" | cut -f 1)"

PARTS=0
while read -r URL SIZE SHA256; do
    PART="$DIR/$PARTS"
    case "$URL" in
        /*) state verifying; mv "$URL" "$PART" || fail ;;
        *) state downloading; download "$URL" "$SIZE" "$PART" || fail ;;
    esac
    awake 60000000000
    [ "$(sha256sum "$PART" | cut -d " " -f 1)" = "$SHA256" ] || { rm -f "$PART"; fail; }
    PARTS=$((PARTS + 1))
done < "$DIR/list"

if [ "$PARTS" -gt 1 ]; then
    setprop sys.onigiri.update.restart ""
    state ready
    tell READY
    until [ "$(getprop sys.onigiri.update.restart)" ]; do sleep 1; done
fi

state verifying
awake 600000000000
# What follows uses up the download, so if it's interrupted the next install starts over.
rm "$DIR/list"
mv "$DIR/0" "$PACKAGE" || fail
PART=1
while [ "$PART" -lt "$PARTS" ]; do
    cat "$DIR/$PART" >> "$PACKAGE" && rm "$DIR/$PART" || { rm -rf "$DIR"; fail; }
    PART=$((PART + 1))
done
sync
uncrypt "$PACKAGE" "$MAP" || { rm -rf "$DIR" "$MAP"; fail; }

state restarting
# Recovery marks each partition it finished so that an interrupted install skips it, and leaves the
# marks behind. A complete build would take the last update's for its own and install nothing.
rm -f /cache/recovery/*.UPDATED
# A chained package keeps the updates it finished in misc's stage field (offset 832, 32 bytes) and
# skips them when the install starts again; clear what an install that never ended left there.
dd if=/dev/zero of="$MISC" bs=32 seek=26 count=1 conv=notrunc 2> /dev/null
echo "--update_package=@$MAP" > /cache/recovery/command && sync && reboot recovery || { rm -rf "$DIR" "$MAP" /cache/recovery/command; fail; }
