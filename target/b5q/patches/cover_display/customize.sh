SET_FLOATING_FEATURE_CONFIG "SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_FOLDABLE_TYPE_FOLD" "TRUE"
SET_FLOATING_FEATURE_CONFIG "SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_FOLDABLE_TYPE_FLIP" --delete
SET_FLOATING_FEATURE_CONFIG "SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_LARGE_COVER_SCREEN" --delete
SET_FLOATING_FEATURE_CONFIG "SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_MODE" "0"
SET_FLOATING_FEATURE_CONFIG "SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_DEFAULT_REFRESH_RATE" "60"
SET_FLOATING_FEATURE_CONFIG "SEC_FLOATING_FEATURE_LCD_CONFIG_HFR_SUPPORTED_REFRESH_RATE" "60"
SET_FLOATING_FEATURE_CONFIG "SEC_FLOATING_FEATURE_LCD_CONFIG_SUB_HFR_MODE" "0"
SET_FLOATING_FEATURE_CONFIG "SEC_FLOATING_FEATURE_LCD_CONFIG_SUB_HFR_SUPPORTED_REFRESH_RATE" "60"

# Quick Shot launches on display 1, which is the disabled inner panel in this ROM, and FlipShot turns
# on a separate cover display, which is the main one here. The F731B One UI 9 file no longer lists Quick
# Shot (the FLIP feature deleted above turns it on); it stays in the list for models that still do.
# Camera Assistant's focus peaking needs two vendor tags (focusPeakingColor and focusPeakingIntensity)
# that the One UI 7 camera HAL doesn't have, so its switch would do nothing.
sed -i -E '/name="SUPPORT_(QUICK_SHOT|FLIP_SHOT|CAMERA_ASSISTANT_FOCUS_PEAKING)"/s/value="true"/value="false"/' \
    "$WORK_DIR/system/system/cameradata/camera-feature.xml"

if [ -z "${ONIGIRI_CACHED_VENDOR_IMG:-}" ]; then
    python3 "$MODPATH/native/patch_camera_hal.py" \
        "$WORK_DIR/vendor/lib64/hw/camera.qcom.so" || ABORT "Cannot patch the camera HAL orientation"
fi

# The cover's resource overlay is named after the model's product (b5qxxx, b5qksx, b5qzhx).
for PATCH in "$MODPATH"/product_overlay/*.patch; do
    APPLY_PATCH "product" "overlay/framework-res__${TARGET_PRODUCT_NAME}__auto_generated_rro_product.apk" "$PATCH" || \
        ABORT "Cannot patch the cover resource overlay"
done

# The cover Home grid steppers, next to ScreenGridPanel.
BUILD_JAVA "system" "system/priv-app/TouchWizHome_2017/TouchWizHome_2017.apk" "smali_classes3" "$MODPATH/java/grid" || \
    ABORT "Cannot build the cover Home grid controls"

# Scroll overflowing non-scrollable content on the cover screen.
BUILD_JAVA "system" "system/framework/framework.jar" "smali_classes6" "$MODPATH/java/coverscroll" || \
    ABORT "Cannot build the cover overflow scroll helper"
