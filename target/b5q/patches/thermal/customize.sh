if ! APK_IS_CACHED system system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk; then
    DECODE_APK system system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk
    if ! APK_IS_CACHED system system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk; then
        python3 "$SRC_DIR/scripts/prepare_cooler_policy.py" \
            "$APKTOOL_DIR/system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk/res/raw" \
            "$APKTOOL_DIR/system/priv-app/SamsungDeviceHealthManagerService/SamsungDeviceHealthManagerService.apk/assets/onigiri-cooler.xml" \
            || ABORT "Cannot build the High performance thermal profile"
    fi
fi
