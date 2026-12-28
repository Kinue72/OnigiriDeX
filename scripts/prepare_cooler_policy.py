#!/usr/bin/env python3
"""Pin the HZL2 Flip5 policy and emit the High performance limiter changes."""
import hashlib
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

HASHES = {
    'siop_default': 'd358450abae9f1c196fcccaf12846835ecbd55f3694e59f44c370774e9bea0b8',
    'siop_model': 'c94ffeddd2b973e6d4df2f6cfe773ca06b8c6afe2ad2e610c91bc8b428a7ae26',
}


def cooler_policy():
    changes = ET.Element('changes')
    ap = ET.SubElement(changes, 'component', name='AP')
    ET.SubElement(ap, 'limiter', name='CPUFreqMax', temp='380:400:420:450',
                  single_temp='380:400:420:450', single_min='3360000:3360000:3360000:3360000',
                  min_high='2092800:1843200:1593600:1363200', min='2092800:1843200:1363200:1132800')
    ET.SubElement(ap, 'limiter', name='GPUFreqMax', temp='380:400:420:450', min='550:401:295:220')
    ET.SubElement(ap, 'limiter', name='OverLimit', temp='380:400:420', value='2342400:2092800:-1')

    low = ET.SubElement(changes, 'scenario', name='DefaultLowHeatMode')
    ET.SubElement(low, 'limiter', name='CPUFreqMax', temp='360:380:400:430',
                  single_temp='360:380:400:430', single_min='2841600:2841600:2841600:2841600',
                  min_high='2092800:1843200:1593600:1363200', min='1843200:1593600:1363200:1132800',
                  max='2841600:2841600:2841600:2726400')
    ET.SubElement(low, 'limiter', name='GPUFreqMax', temp='360:380:400:430',
                  min='348:295:295:220', max='615:615:615:615')
    ET.SubElement(low, 'limiter', name='OverLimit', temp='360:380:400', value='2227200:1977600:-1')

    for name in ('SIPStart', 'AppStart', 'Badge', 'CallStart', 'WakeUp'):
        scenario = ET.SubElement(changes, 'scenario', name=name)
        ET.SubElement(scenario, 'limiter', name='CPUFreqMax', temp='380:400:420:440:450:470',
                      value='-1:2841600:2476800:1843200:1843200:1248000')

    cp = ET.SubElement(changes, 'component', name='CP')
    ET.SubElement(cp, 'limiter', name='CpLowMode', temp='340:360:440:460')
    for name in ('SCellDropNSA', 'SCellDropSA', 'SADisable', 'LteCCDrop'):
        ET.SubElement(cp, 'limiter', name=name, temp='440:460')

    for name in ('Dex', 'MultiWindow'):
        scenario = ET.SubElement(changes, 'scenario', name=name)
        ET.SubElement(scenario, 'limiter', name='LimitHrr', temp='440:460')
        if name == 'Dex':
            ET.SubElement(scenario, 'limiter', name='DynamicFpsLevel', temp='440:460')
    return changes


def main(source, output):
    for name, expected in HASHES.items():
        if hashlib.sha256((source / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Unsupported Samsung thermal table: {name}')
    policy = cooler_policy()
    ET.indent(policy)
    ET.ElementTree(policy).write(output, encoding='utf-8', xml_declaration=True)


if __name__ == '__main__':
    main(Path(sys.argv[1]), Path(sys.argv[2]))
