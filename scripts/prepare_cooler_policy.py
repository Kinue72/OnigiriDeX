#!/usr/bin/env python3
"""Pin the HZL2 Flip5 policy and emit the High performance limiter changes."""
import hashlib
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

# Of the decrypted tables: Samsung encrypts the same ones afresh for every build and region.
HASHES = {
    'siop_default': '78994fdb4c3e2ebee66f3919bfde7f6ecc80ce4d10edff1055031791270a5d66',
    'siop_model': 'f10d1ce3cced189f77b2f1ebd34581da74e4acaa8c5102904cede60a28e0a4d1',
}
KEY = hashlib.sha256(b'siop_b5q_sm8550').hexdigest()


def table_hash(path):
    data = path.read_bytes()
    table = subprocess.run(['openssl', 'enc', '-d', '-aes-256-cbc', '-K', KEY, '-iv', data[:16].hex()],
                           input=data[16:], capture_output=True)
    return hashlib.sha256(table.stdout).hexdigest() if table.returncode == 0 else None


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
        if table_hash(source / name) != expected:
            raise ValueError(f'Unsupported Samsung thermal table: {name}')
    policy = cooler_policy()
    ET.indent(policy)
    ET.ElementTree(policy).write(output, encoding='utf-8', xml_declaration=True)


if __name__ == '__main__':
    main(Path(sys.argv[1]), Path(sys.argv[2]))
