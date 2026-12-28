SET_FLOATING_FEATURE_CONFIG "SEC_FLOATING_FEATURE_COMMON_SUPPORT_DESKTOP_WINDOWING" "TRUE"

if [ -z "${ONIGIRI_CACHED_VENDOR_IMG:-}" ]; then
    # Reuse the display sysfs label that already permits init and system_server writes and Settings
    # reads.
    for PARAM in secdp_high_refresh secdp_prefer_high_refresh secdp_ddc_brightness secdp_hdr; do
        DEX_LABEL="(genfscon sysfs \"/module/msm_drm/parameters/$PARAM\" (u object_r sysfs_ss_writable ((s0) (s0))))"
        if ! grep -qFx "$DEX_LABEL" "$WORK_DIR/vendor/etc/selinux/vendor_sepolicy.cil"; then
            printf '%s\n' "$DEX_LABEL" >> "$WORK_DIR/vendor/etc/selinux/vendor_sepolicy.cil"
        fi
    done
    # init hands secdp_ddc_brightness to system_server's uid (onigiri-dex-display.rc).
    DEX_RULE='(allow init_33_0 sysfs_ss_writable (file (setattr)))'
    if ! grep -qFx "$DEX_RULE" "$WORK_DIR/vendor/etc/selinux/vendor_sepolicy.cil"; then
        printf '%s\n' "$DEX_RULE" >> "$WORK_DIR/vendor/etc/selinux/vendor_sepolicy.cil"
    fi
fi

ZONES="$MODPATH/java/zones"
mkdir -p "$APKTOOL_DIR-tmp"
ZONES_SERVER="$(mktemp -d "$APKTOOL_DIR-tmp/zones.XXXXXX")"
for CLASS in OnigiriZones OnigiriZoneOverlay; do
    sed 's/^package com\.android\.wm\.shell\.freeform;$/package com.android.server.wm;/' \
        "$ZONES/src/com/android/wm/shell/freeform/$CLASS.java" > "$ZONES_SERVER/$CLASS.java"
done
{ BUILD_JAVA "system_ext" "priv-app/SystemUI/SystemUI.apk" "smali_classes4" "$ZONES" "$ZONES/src/com/android/wm/shell" && \
    BUILD_JAVA "system" "system/framework/services.jar" "smali_classes2" "$ZONES" "$ZONES/src/com/android/server" "$ZONES_SERVER" \
        "$MODPATH/java/light" && \
    BUILD_JAVA "system" "system/priv-app/TouchWizHome_2017/TouchWizHome_2017.apk" "smali_classes4" "$MODPATH/java/home"; } || \
    ABORT "Cannot build Onigiri's DeX classes"
