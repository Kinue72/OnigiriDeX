#!/system/bin/sh
# Bypass charging: on a 15W or faster wall charger, run the phone straight from the charger
# and leave the battery alone. Never on a computer's USB port. Started by onigiri-bypass.rc.
#
#   persist.sys.onigiri.bypass_charging   true|false   (Settings > Onigiri settings, off by default)
#
# Uses the same kernel pass-through as Game Booster's "Pause USB Power Delivery"
# (Settings.System pass_through, written to the node by BatteryService). Game Booster turns
# the node off when a game closes, so it is checked again every INTERVAL seconds.

PSY=/sys/class/power_supply
NODE=$PSY/battery/pass_through
# battery/hv_charger_status is what Settings shows as the charging speed: 0 normal, 1 fast
# charging (15W), 2 and up super fast charging (25W or more). The kernel's pass-through is patched
# (external/patches/kernel/0011) to run on any of these at 9V, not only on PPS.
MIN_HV=1
INTERVAL=5
# Checks in a row the charger must read slower than MIN_HV before bypass turns off. The
# speed dips while the charger renegotiates; each off/on restarts the kernel's pass-through,
# which waits 5s and takes a new battery level to hold.
SLOW_CHECKS=3

log() { /system/bin/log -t onigiri-bypass "$*"; }
online() { [ "$(cat $PSY/$1/online 2>/dev/null)" = 1 ]; }

# 0 wanted, 1 no wall charger (unplugged, or a computer's plain USB port: usb is SDP/CDP),
# 2 wall charger slower than MIN_HV. A computer's USB-C port that supplies power over PD
# reads as ac with a fast hv_charger_status, so it gets bypass like a wall charger of the
# same speed.
wanted() {
    online usb && return 1
    online ac || return 1
    hv=$(cat $PSY/battery/hv_charger_status 2>/dev/null)
    [ "${hv:-0}" -ge $MIN_HV ] 2>/dev/null || return 2
}

# The node reads back 0 when off and 1 or 2 when on.
passing() { [ "$(cat $NODE 2>/dev/null)" != 0 ]; }

# Turn pass-through off, unless Game Booster has it on for a game.
release() {
    passing || return 0
    [ "$(settings get system pass_through 2>/dev/null)" = 1 ] && return 0
    echo 0 > $NODE && log "off"
}

if [ ! -e $NODE ]; then
    log "$NODE missing: bypass charging unsupported"
    setprop ctl.stop onigiri-bypass
    exit 0
fi

slow=0
while :; do
    if [ "$(getprop persist.sys.onigiri.bypass_charging)" != true ]; then
        release
        # init restarts the service when it exits; onigiri-bypass.rc starts it again once
        # enabled, including when that happened while this cleanup ran.
        [ "$(getprop persist.sys.onigiri.bypass_charging)" = true ] && continue
        setprop ctl.stop onigiri-bypass
        exit 0
    else
        wanted
        case $? in
        0)
            slow=0
            passing || { echo 1 > $NODE && log "on (hv_charger_status $hv)"; }
            ;;
        2)
            slow=$((slow + 1))
            [ $slow -ge $SLOW_CHECKS ] && release
            ;;
        *)
            slow=0
            release
            ;;
        esac
    fi
    sleep $INTERVAL
done
