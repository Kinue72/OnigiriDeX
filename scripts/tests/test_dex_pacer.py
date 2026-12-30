#!/usr/bin/env python3
"""Run the monitor daemon's display selection and pacesetter lifecycle with fake Android services."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'target/b5q/patches/cover_display/system/bin/onigiri-mirror.sh'
FUNCTIONS = SCRIPT.read_text().split('mkdir -p $DATA')[0]
ANDROID = r'''
DP=status
SF_CPUS=cpus
echo 0-6 > cpus
echo connected > "$DP"
display='  mBaseDisplayInfo=DisplayInfo{"LG", displayId 7, displayGroupId 0, real 3840 x 2160, mode 4, renderFrameRate 60.0, supportedModes [{id=1, fps=60.0, vsync=60.0}, {id=4, parentModeId=4, sfModeId=1, flags=, width=3840, height=2160, fps=164.96, vsync=164.96}], state ON, committedState ON, type EXTERNAL, uniqueId "local:4611686018427388180", app 3840 x 2160, canHostTasks false}'
dumpsys() {
    case "$*" in
        display) echo "$display" ;;
        "SurfaceFlinger --scheduler") echo "  pacesetterDisplayId=$current"; echo "  forcedPacesetterDisplayId=$forced" ;;
    esac
}
service() {
    echo "$*" >>calls
    [ "$deny" = yes ] || { current=$5; forced=${5:-nullopt}; }
}
getprop() {
    case $1 in
        persist.sys.onigiri.mirror_high_refresh) echo "$mirror" ;;
        persist.sys.onigiri.dex_high_refresh) echo "$dex" ;;
    esac
}
setprop() { echo "$*" >>calls; }
cmd() { echo "$*" >>calls; }
log() { :; }
settings() { echo "$saver"; }
mirror=true
published=0
'''
ID = '4611686018427388180'
FORCE = f'call SurfaceFlingerAIDL 84 i64 {ID}'
RESET = 'call SurfaceFlingerAIDL 85'
CHANGE = 'display onigiri-mirror-changed'


class MonitorTest(unittest.TestCase):
    def run_shell(self, body):
        with tempfile.TemporaryDirectory() as directory:
            return subprocess.check_output(['bash', '-c', FUNCTIONS + ANDROID + body],
                                           text=True, cwd=directory).splitlines()

    def test_active_mode_not_render_rate_and_physical_not_logical_id(self):
        self.assertEqual(self.run_shell('''
monitor
display=${display/false/true}
monitor
display=${display/state ON/state OFF}
monitor
echo disconnected > "$DP"
monitor || :
'''), [f'{ID} 164.96 2560x1440', f'{ID} 164.96 dex 7', 'hold'])

    def test_mirroring_size_follows_the_monitor_and_keeps_big_screen_layouts(self):
        sizes = self.run_shell('''
getprop() { echo "$size"; }
for shape in 1920x1080 2244x1402 1402x2244; do
    for size in small "" large; do echo "$shape $(density $shape)"; done
done
''')
        self.assertEqual([int(line.split()[1]) for line in sizes[3:6]], [241, 320, 367])
        self.assertEqual([line.split()[1] for line in sizes[3:6]], [line.split()[1] for line in sizes[6:]])
        for line in sizes:
            shape, dpi = line.split()
            self.assertGreaterEqual(min(map(int, shape.split('x'))) * 160 / int(dpi), 600, line)

    def test_reclaims_lost_clock_then_resets_on_disconnect(self):
        self.assertEqual(self.run_shell('''
pace $(monitor)
pace $(monitor)
current=132
pace $(monitor)
deny=yes
pace
deny=no
pace
pace
cat calls
'''), [FORCE, 'sys.onigiri.mirror_rate 165', CHANGE, FORCE, RESET, 'sys.onigiri.mirror_rate 0', CHANGE, RESET])

    def test_dex_has_its_own_switch_no_display_zero_override_and_stops_for_power_saving(self):
        self.assertEqual(self.run_shell('''
display=${display/false/true}
pace $(monitor)
dex=true
pace $(monitor)
saver=1
pace $(monitor)
saver=0
pace $(monitor)
dex=false
pace $(monitor)
cat calls
'''), [FORCE, RESET, FORCE, RESET])

    def test_only_publish_confirmed_rate(self):
        self.assertEqual(self.run_shell('''
display=${display/164.96/239.99}
deny=yes
pace $(monitor)
deny=no
pace $(monitor)
display=${display/mode 4/mode 1}
pace $(monitor)
cat calls
'''), [FORCE, FORCE, 'sys.onigiri.mirror_rate 240', CHANGE, RESET, 'sys.onigiri.mirror_rate 0', CHANGE])

    def test_surfaceflinger_leaves_the_little_cores_only_while_a_monitor_leads(self):
        self.assertEqual(self.run_shell('''
deny=yes
pace $(monitor)
cat cpus
deny=no
pace $(monitor)
cat cpus
echo 0-6 > cpus
pace $(monitor)
cat cpus
pace
cat cpus
'''), ['0-6', '3-7', '3-7', '0-6'])


if __name__ == '__main__':
    unittest.main()
