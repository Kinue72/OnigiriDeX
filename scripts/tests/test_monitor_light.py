#!/usr/bin/env python3
"""Builds and runs MonitorLightTest: when the light moves the monitor, and what its slider teaches."""
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

with tempfile.TemporaryDirectory(prefix='monitor-light-javac-') as classes:
    subprocess.run(['javac', '--release', '8', '-Xlint:-options', '-d', classes,
                    str(ROOT / 'target/b5q/patches/dex/java/light/MonitorLight.java'),
                    str(ROOT / 'scripts/tests/MonitorLightTest.java')], check=True)
    subprocess.run(['java', '-ea', '-cp', classes, 'moe.foss.onigiri.MonitorLightTest'], check=True)
print('monitor light OK')
