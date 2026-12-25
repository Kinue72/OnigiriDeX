# Stock recovery only installs packages signed with a key in its otacerts.zip. Swap Samsung's
# keys for the Onigiri OTA key, so it installs Onigiri OTAs (scripts/make_ota.sh) and nothing else.
# Also turn a full CSC flash into a factory reset (see recovery/onigiri-csc-wipe.sh).
RECOVERY="$WORK_DIR/kernel/recovery.img"
if [ ! -f "$RECOVERY" ]; then
    LOGE "Stock recovery.img is missing: re-extract the target firmware with \"extract_fw --force\""
    exit 1
fi

mkdir -p "$TMP_DIR" "$APK_CACHE_DIR"
REC_KEY="$(sha256sum "$RECOVERY" "$SRC_DIR/security/onigiri_ota.x509.pem" \
    "$MODPATH/customize.sh" "$MODPATH/recovery/onigiri-csc-wipe.rc" \
    "$MODPATH/recovery/onigiri-csc-wipe.sh" "$TOOLS_DIR/bin/magiskboot" | cut -d " " -f 1 | sha256sum | cut -c1-40)"
REC_CACHED="$APK_CACHE_DIR/recovery-$REC_KEY.img"
if [ -f "$REC_CACHED" ]; then
    LOG "- Repacking recovery.img (unchanged, from the cache)"
    touch "$REC_CACHED"
    cp --reflink=auto "$REC_CACHED" "$RECOVERY" || exit 1
else
    STAGE="$(mktemp -d "$TMP_DIR/recovery.XXXXXX")"
    cp "$SRC_DIR/security/onigiri_ota.x509.pem" "$STAGE/"
    # zip records the file's time: a fixed one keeps an unchanged recovery byte-identical across builds.
    TZ=UTC touch -d "2022-01-01 00:00:00" "$STAGE/onigiri_ota.x509.pem"
    EVAL "cd \"$STAGE\" && magiskboot unpack \"$RECOVERY\" && TZ=UTC zip -q -X otacerts.zip onigiri_ota.x509.pem && \
        magiskboot cpio ramdisk.cpio \"add 0644 system/etc/security/otacerts.zip otacerts.zip\" \
            \"add 0644 system/etc/init/onigiri-csc-wipe.rc $MODPATH/recovery/onigiri-csc-wipe.rc\" \
            \"add 0755 system/bin/onigiri-csc-wipe.sh $MODPATH/recovery/onigiri-csc-wipe.sh\" && \
        magiskboot repack \"$RECOVERY\" recovery.img" || exit 1
    { cp --reflink=auto "$STAGE/recovery.img" "$REC_CACHED.$$" && mv -f "$REC_CACHED.$$" "$REC_CACHED"; } ||
        rm -f "$REC_CACHED.$$"
    mv -f "$STAGE/recovery.img" "$RECOVERY"
    rm -rf "$STAGE"
fi
