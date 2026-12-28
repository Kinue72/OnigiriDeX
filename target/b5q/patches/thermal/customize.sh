SDHMS=system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk
ADD_TO_WORK_DIR "$TARGET_SYSTEM_FIRMWARE" system "$SDHMS"
BUILD_JAVA system "$SDHMS" smali "$MODPATH/java" || ABORT "Cannot build the High performance policy loader"
if ! APK_IS_CACHED system "$SDHMS"; then
    python3 "$SRC_DIR/scripts/prepare_cooler_policy.py" \
        "$APKTOOL_DIR/$SDHMS/assets" "$APKTOOL_DIR/$SDHMS/assets/onigiri-cooler.xml" \
        || ABORT "Cannot build the High performance thermal profile"
fi
