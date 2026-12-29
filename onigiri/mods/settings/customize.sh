SET_PROP "system" "ro.onigiri.codename" "$ROM_CODENAME"

# Software update and the zone spacing slider, in our own dex: how full the stock ones are changes
# with every One UI (One UI 9's main dex is at the 64K method reference limit).
BUILD_JAVA "system" "system/priv-app/SecSettings/SecSettings.apk" "smali_classes5" "$MODPATH/java/SecSettings" || \
    ABORT "Cannot build the Settings Java"

if [ -z "${ONIGIRI_CACHED_VENDOR_IMG:-}" ]; then
    # Run the charger hook in Samsung's lpm domain, which can already read the /cache marker and
    # battery nodes, run toybox and set sys.powerctl. It still needs sh as an entrypoint, /dev/kmsg
    # for the hook's log, and misc plus /proc/cmdline for the warning-skip cookie (lpm's denials
    # there are silent). Types must exist: init compiles this at boot.
    for AUTOBOOT_RULE in \
        '(allow lpm_33_0 shell_exec_33_0 (file (entrypoint)))' \
        '(allow lpm_33_0 kmsg_device_33_0 (chr_file (getattr open write)))' \
        '(allow lpm_33_0 misc_block_device_33_0 (blk_file (getattr open read write)))' \
        '(allow lpm_33_0 proc_cmdline_33_0 (file (getattr open read)))'; do
        if ! grep -qFx "$AUTOBOOT_RULE" "$WORK_DIR/vendor/etc/selinux/vendor_sepolicy.cil"; then
            printf '%s\n' "$AUTOBOOT_RULE" >> "$WORK_DIR/vendor/etc/selinux/vendor_sepolicy.cil"
        fi
    done
fi
