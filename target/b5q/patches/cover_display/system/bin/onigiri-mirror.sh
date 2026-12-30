#!/system/bin/sh
# What the phone does while a wired monitor runs, polled every 2 s; started by onigiri-mirror.rc.
# - Pace: with the matching high refresh switch on, the monitor becomes SurfaceFlinger's
#   pacesetter (AIDL call 84, undone by 85), so mirroring and DeX follow its rate while the cover
#   stays at 60 Hz. The confirmed rate is published for the apps that ask (framework.jar 0004).
# - Fit: while the monitor mirrors the phone, display 0 takes the monitor's shape, so the mirror
#   fills it. "Fit mirroring to monitor" (on by default) turns that off, "Mirroring size" says how
#   big things are.
# - Zone apps: opened once each time DeX starts.
# - Power saving, which holds every screen to 60 Hz, stays off while the phone charges; without
#   a charger it keeps the monitor from leading.

DP=/sys/class/drm/card0-DP-1/status
SF_CPUS=/dev/cpuset/sf/cpus  # 0-6 in the firmware
MAX_WIDTH=2560  # a wider monitor gets the same shape, rendered smaller and scaled up
STEADY=5        # polls (2 s apart) mirroring must hold before resizing
RATE=sys.onigiri.mirror_rate
FIT=sys.onigiri.mirror_fit
SIZE=persist.sys.onigiri.mirror_size
DATA=/data/misc/onigiri-mirror
# Display 0's size and density from before, and the physical size of the panel they belong to;
# present while ours apply, so a restart or reboot in between still puts them back.
SAVED=$DATA/saved
# Power saving was on when charging started; it goes back on once charging stops.
SAVER=$DATA/power-saving
UNPLUGGED=3  # polls without charging before that: USB mode changes drop the charger for ~1 s

log() { /system/bin/log -t onigiri-mirror "$*"; }

# "<display id> <Hz> dex <desktop id>" or "<display id> <Hz> <WxH>" for the monitor, "hold" while
# it sleeps, nothing without one.
monitor() {
    read status 2>/dev/null < "$DP"
    [ "$status" = connected ] || return
    external=$(dumpsys display | grep -F 'mBaseDisplayInfo=DisplayInfo{' |
        grep -F ', type EXTERNAL,' | grep -m1 -F 'uniqueId "local:') || return
    case $external in *', state ON,'*) ;; *) echo hold; return ;; esac
    id=$(echo "$external" | sed -n 's/.*uniqueId "local:\([0-9]*\)".*/\1/p')
    mode=$(echo "$external" | sed -n 's/.*[,] mode \([0-9]*\),.*/\1/p')
    [ -n "$id" ] && [ -n "$mode" ] || return
    hz=$(echo "$external" | sed -n "s/.*{id=$mode,[^}]* fps=\\([0-9.]*\\),.*/\\1/p")
    case $external in
        *', canHostTasks true'*)
            desktop=$(echo "$external" | sed -n 's/.*displayId \([0-9]*\),.*/\1/p')
            [ -n "$desktop" ] && echo "$id ${hz:-0} dex $desktop"
            ;;
        *', canHostTasks false'*)
            set -- $(echo "$external" | sed -n 's/.*real \([0-9]*\) x \([0-9]*\),.*/\1 \2/p')
            [ -n "$2" ] || return
            if [ "$1" -gt "$MAX_WIDTH" ]; then
                echo "$id ${hz:-0} ${MAX_WIDTH}x$(($2 * MAX_WIDTH / $1))"
            else
                echo "$id ${hz:-0} ${1}x$2"
            fi
            ;;
    esac
}

leader() {
    dumpsys SurfaceFlinger --scheduler | sed -n 's/^ *pacesetterDisplayId=\([0-9]*\).*/\1/p' | head -n 1
}

# Whether no display is forced to lead.
unforced() {
    dumpsys SurfaceFlinger --scheduler | grep -q 'forcedPacesetterDisplayId=nullopt'
}

# Keep SurfaceFlinger off the little cores (0-2) while a monitor leads ("$1" is yes), and give them
# back after: drawing the cover and the monitor takes it 10-15 ms per frame there, too long for a
# 144 Hz monitor, and 6 ms on the others. Checked every poll, as something else may undo it: a
# `taskset` mask was gone again minutes later on Android 17.
sf_cpus() {
    read -r cpus 2>/dev/null < "$SF_CPUS" || return
    case $1$cpus in
        yes3-7) ;;
        yes*) echo 3-7 > "$SF_CPUS" ;;
        3-7) echo 0-6 > "$SF_CPUS" ;;
    esac
}

# Let the monitor "$1" lead at "$2" Hz if its switch is on ("$3" is dex for DeX) and power saving
# is not, else undo it.
pace() {
    rate=0
    want=
    leads=
    case $3 in
        dex) switch=dex_high_refresh ;;
        *) switch=mirror_high_refresh ;;
    esac
    if [ -n "$1" ] && [ "${2%%.*}" -gt 60 ] && [ "$(getprop persist.sys.onigiri.$switch)" = true ] &&
        [ "$(settings get global low_power)" != 1 ]; then
        want=$1
    fi
    if [ -n "$want" ]; then
        active=$(leader)
        if [ "$paced" != "$want" ] || [ "$active" != "$want" ]; then
            service call SurfaceFlingerAIDL 84 i64 "$want" >/dev/null
            paced=$want
            active=$(leader)
            [ "$active" = "$want" ] && log "monitor $want pacing at $2 Hz"
        fi
        [ "$active" = "$want" ] && leads=yes
        if [ -n "$leads" ] && [ "$3" != dex ]; then
            rate=${2%%.*}
            case $2 in *.[5-9]*) rate=$((rate + 1)) ;; esac
        fi
    elif [ -n "$paced" ]; then
        # `service` succeeds even when the call fails: ask, and try again next poll if it did.
        service call SurfaceFlingerAIDL 85 >/dev/null
        unforced && paced=
    fi
    sf_cpus "$leads"
    if [ "$published" != "$rate" ]; then
        setprop "$RATE" "$rate" && cmd display onigiri-mirror-changed && published=$rate
    fi
}

# The cover's current "size" or "density": its override (with "override"), else the physical
# value. Never restore with `wm size reset`: Samsung's reset forces a resolution of its own
# (840x808 on the cover), while setting the physical value clears the override.
current() {
    value=$(wm $1 -d 0)
    [ "$2" = override ] && echo "$value" | sed -n "s/^Override $1: //p" | grep . ||
        echo "$value" | sed -n "s/^Physical $1: //p"
}

# Whether "Fit mirroring to monitor" is on (unset counts as on).
fit_on() {
    [ "$(getprop persist.sys.onigiri.mirror_fit_monitor)" != false ]
}

# Whether "$1" is a "WxH DENSITY" pair worth handing to wm.
valid() {
    echo "$1" | grep -qxE '[1-9][0-9]*x[1-9][0-9]* [1-9][0-9]*'
}

# The shape $1 as display 0's panel can take it: the window manager caps a forced size at 3x the
# panel's longer side (2244 on the cover) by cutting that side alone, which squashed a 2560x1600
# monitor, so a larger shape is scaled down whole instead. A forced size is in the panel's own
# orientation, so a portrait panel (the inner one) gets it turned upright: in landscape (FIT) it
# then has the monitor's shape. Fails if the panel size is unknown.
shape() {
    set -- ${1%x*} ${1#*x} $(current size | tr x ' ')
    [ -n "$4" ] || return 1
    max=$((3 * ($3 > $4 ? $3 : $4)))
    big=$(($1 > $2 ? $1 : $2))
    [ $big -gt $max ] && set -- $(($1 * max / big)) $(($2 * max / big)) $3 $4
    if [ $3 -lt $4 ]; then
        echo ${2}x$1
    else
        echo ${1}x$2
    fi
}

# The density that makes things as big as "Mirroring size" says on a display 0 of shape $1. Its
# shorter side gets the same number of dp whatever the monitor's resolution, never under the 600
# where apps and Home fall back to phone layouts.
density() {
    set -- ${1%x*} ${1#*x}
    case $(getprop $SIZE) in
        small) dp=930 ;;
        large) dp=610 ;;
        *) dp=700 ;;
    esac
    echo $((160 * ($1 < $2 ? $1 : $2) / dp))
}

# Give display 0 the monitor's shape $1. Its own values are saved first (through a temp file, so
# a crash never leaves a half-written one), and not resized unless they could be.
fit() {
    if [ ! -e $SAVED ]; then
        own="$(current size override) $(current density override)"
        valid "$own" && echo "$own $(current size)" > $SAVED.tmp && mv $SAVED.tmp $SAVED ||
            return 1
    fi
    fitted=$(shape $1) && wm size $fitted -d 0 && wm density $(density $fitted) -d 0
}

# Put the values saved in $1 (SAVED by default) back, or the physical ones if the file is
# unusable or belongs to another panel size (the phone opened or closed with "Use inner screen"
# on, or "Hide camera cutout" switched meanwhile). The file is kept until both are set, so a
# failure is retried.
restore() {
    file=${1:-$SAVED}
    [ -e $file ] || return 0
    read size density panel < $file
    own="$size $density"
    [ -n "$panel" ] && [ "$panel" != "$(current size)" ] && own=
    valid "$own" || own="$(current size) $(current density)"
    valid "$own" || return 1
    set -- $own
    wm size $1 -d 0 && wm density $2 -d 0 && rm -f $file
}

charging() {
    for supply in ac usb wireless pogo; do
        read online 2>/dev/null < /sys/class/power_supply/$supply/online && [ "$online" = 1 ] &&
            return 0
    done
    return 1
}

# Power saving off while charging, back on afterwards if it was on. Car standby turns it on by
# itself when the car goes off, after this has already put it back.
power_saving() {
    if charging; then
        unplugged=0
        [ "$(settings get global low_power)" = 1 ] || return 0
        touch $SAVER && { settings put global low_power 0 || rm -f $SAVER; } &&
            log "power saving off while charging"
    elif [ -e $SAVER ]; then
        unplugged=$((unplugged + 1))
        [ $unplugged -ge $UNPLUGGED ] || return 0
        settings put global low_power 1 && rm -f $SAVER && log "power saving back on"
    fi
}

# Apps given the zones of the current layout, if any.
zone_apps() {
    case "$(getprop persist.sys.onigiri.dex_zones)" in
        map_left | map_right) zones="0 1" ;;
        columns | priority) zones="0 1 2" ;;
        grid) zones="0 1 2 3" ;;
        *) return ;;
    esac
    for zone in $zones; do
        getprop persist.sys.onigiri.dex_zone_app.$zone
    done
}

# Start the zone apps on the DeX desktop $1; the window manager opens each in its zone.
open_zone_apps() {
    apps=$(echo $(zone_apps))
    [ -n "$apps" ] || return
    for app in $apps; do
        # The package's own launcher activity (resolve-activity can answer with the chooser).
        activity=$(cmd package query-activities --brief --components -a android.intent.action.MAIN \
            -c android.intent.category.LAUNCHER $app | grep / | head -n 1)
        # As a launcher does, so an open task comes to the front instead of getting a new activity.
        [ -n "$activity" ] && am start --display $1 -a android.intent.action.MAIN \
            -c android.intent.category.LAUNCHER -n "$activity" >/dev/null 2>&1
    done
    log "opened zone apps: $apps"
}

mkdir -p $DATA
applied=
# Display 0's physical size and "Mirroring size" when the fit was applied: refit on another.
fit_as=
[ -e $SAVED ] && applied=unknown  # left applied by an earlier run: recheck at once
seen=
count=0
had_dex=  # DeX ran on this monitor
unplugged=0
paced=unknown
published=$(getprop "$RATE")
while :; do
    power_saving
    snapshot=$(monitor)
    [ "$snapshot" = hold ] && { pace; sleep 2; continue; }
    now=${snapshot#* * }
    # The same monitor and desktop at another rate is not a new one.
    if [ "${snapshot%% *} $now" = "$seen" ]; then
        count=$((count + 1))
    else
        seen="${snapshot%% *} $now"
        count=0
    fi
    if [ "$count" -ge 2 ]; then
        pace $snapshot
    else
        pace
    fi
    case $now in
        dex*)
            had_dex=1
            # On the second poll, once the desktop has settled: once per DeX start. In the
            # background, so a slow launch never holds up the cover.
            [ $count = 1 ] && { open_zone_apps ${now#dex } & }
            now=
            ;;
        '') had_dex= ;;
    esac
    # Plugging in a monitor often starts DeX a few seconds later: wait for mirroring to hold, so
    # docking doesn't relayout the cover twice. Turning DeX off is the user's choice, and putting
    # the cover back never waits.
    want=$applied
    if [ -z "$now" ]; then
        want=
    elif [ -n "$had_dex" ] || [ $count -ge $STEADY ]; then
        want=$now
    fi
    fit_to=$want
    fit_on || fit_to=
    fitting=
    [ -n "$fit_to" ] && fitting=1
    [ "$(getprop $FIT)" = "$fitting" ] || setprop $FIT "$fitting"
    # Only a change that went through counts as applied: a failed one is retried next poll. A
    # saved file means the cover may be off its own size (even after a half-done fit), so it is
    # put back whenever no fit is wanted.
    if [ -n "$fit_to" ]; then
        as="$(current size) $(getprop $SIZE)"
        { [ "$fit_to" != "$applied" ] || [ "$as" != "$fit_as" ]; } && fit $fit_to &&
            applied=$fit_to && fit_as=$as && log "fit to the monitor: $fit_to on $as"
    elif [ -e $SAVED ]; then
        restore && applied= && log "display 0 restored"
    fi
    sleep 2
done
