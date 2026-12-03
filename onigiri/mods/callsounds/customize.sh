if ! APK_IS_CACHED "system" "system/priv-app/Telecom/Telecom.apk"; then
    DECODE_APK "system" "system/priv-app/Telecom/Telecom.apk"
    if ! APK_IS_CACHED "system" "system/priv-app/Telecom/Telecom.apk"; then
        cp -a --preserve=all "$SRC_DIR/onigiri/mods/callsounds/Telecom.apk/"* "$APKTOOL_DIR/system/priv-app/Telecom/Telecom.apk"
    fi
fi
