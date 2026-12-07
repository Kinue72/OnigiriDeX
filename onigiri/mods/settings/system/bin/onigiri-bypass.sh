#!/system/bin/sh
# Bypass charging: on a wired 15W or faster power source, run the phone straight from it and
# leave the battery alone. Started by onigiri-bypass.rc.
#
#   persist.sys.onigiri.bypass_charging   true|false   (Settings > Onigiri settings, off by default)
#
# Uses the kernel pass-through behind Game Booster's "Pause USB Power Delivery" (Settings.System
# pass_through, written to the node by BatteryService), in the Onigiri mode added by
# external/patches/kernel/0013. The kernel picks the sources (AFC/QC, and PD of 15W or more,
# including DeX hubs and a computer's USB-C port), the voltage, the 20% battery floor, and
# plugging and unplugging; this script only keeps the mode selected while the switch is on.
# Game Booster turns the node off when a game closes, so it is checked every INTERVAL seconds.

NODE=/sys/class/power_supply/battery/pass_through
# Node value that selects the Onigiri mode. It reads back 2 while enabled, like Game Booster's 1.
ONIGIRI=3
INTERVAL=5

log() { /system/bin/log -t onigiri-bypass "$*"; }
enabled() { [ "$(getprop persist.sys.onigiri.bypass_charging)" = true ]; }

# Turn pass-through off, unless Game Booster has it on for a game. Fails if the node does not
# read back 0, so the caller retries instead of stopping with pass-through still on.
release() {
    [ "$(cat $NODE 2>/dev/null)" = 0 ] && return 0
    [ "$(settings get system pass_through 2>/dev/null)" = 1 ] && return 0
    echo 0 > $NODE 2>/dev/null
    if [ "$(cat $NODE 2>/dev/null)" = 0 ]; then
        log "off"
        return 0
    fi
    log "failed to turn off pass-through"
    return 1
}

# init restarts a service that exits, so the script stops itself through ctl.stop.
# onigiri-bypass.rc starts it again when the switch is turned back on meanwhile.
stop() {
    setprop ctl.stop onigiri-bypass
    exit 0
}

if [ ! -e $NODE ]; then
    log "$NODE missing: bypass charging unsupported"
    # Stopping now would only make onigiri-bypass.rc start the service again while the switch
    # is on, so wait for the switch instead.
    while enabled; do sleep 60; done
    stop
fi

while :; do
    if ! enabled; then
        if release; then
            enabled && continue
            stop
        fi
    elif [ "$(cat $NODE 2>/dev/null)" = 0 ]; then
        # Off: not yet set, or Game Booster turned it off after a game. Any other value, or a
        # failed read, leaves the node alone.
        echo $ONIGIRI > $NODE 2>/dev/null && log "on"
    fi
    sleep $INTERVAL
done
