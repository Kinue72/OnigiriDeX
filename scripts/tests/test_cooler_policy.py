#!/usr/bin/env python3
"""The cooler profile must not replace the Flip5's safety or calibration data."""
import subprocess
import importlib.util
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('cooler', ROOT / 'scripts/prepare_cooler_policy.py')
cooler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cooler)


def final_stage(limiter):
    """SDHMS expands a single temp by gap per stage; the last stage enters at temps[-1] and
    leaves below temps[-2]."""
    temps = [int(t) for t in limiter.get('temp').split(':')]
    stages = len(limiter.get('value').split(':'))
    if len(temps) == 1:
        temps = [temps[0] + i * int(limiter.get('gap', '20')) for i in range(stages)]
    return temps[-1], temps[-2]


class CoolerPolicyTest(unittest.TestCase):
    def test_apply_to_parsed_flip_policy(self):
        self.stock = ET.fromstring('''<siop_document>
          <overheatcontrol><complex><EMR formula="SKIN" temp="470"/>
            <SS formula="SKIN*BAT" temp="550.470"/></complex></overheatcontrol>
          <modelsettings><Skin type="LRP2"/><sensors><custom value="keep"/></sensors></modelsettings>
          <components>
            <component name="AP" tempType="SKIN"><limiter multistage="1" name="CPUFreqMax" temp="360:390:410:440"/>
              <limiter multistage="1" name="GPUFreqMax" temp="360:390:410:440"/>
              <limiter name="OverLimit" value="2092800:1977600:-1"/>
              <limiter name="JobRestriction" temp="360" value="-1:1"/></component>
            <component name="CP" tempType="SKIN"><limiter name="CpLowMode" temp="340:360:415:440" value="-1:2:2:1"/>
              <limiter name="CpLowMode" temp="415:440" region="China" value="-1:1"/>
              <limiter name="SADisable" temp="430:450" value="-1:1"/>
              <limiter name="SCellDropNSA" temp="420:425" value="-1:1"/></component>
            <component name="CP" tempType="SKIN" region="JP"><limiter name="SADisable" temp="420:440"/></component>
            <component name="DISPLAY" tempType="SKIN"><limiter name="Brightness" temp="399:400:420:450:470"/></component>
          </components>
          <scenarios><scenario name="DefaultLowHeatMode" tempType="SKIN">
            <limiter multistage="1" name="CPUFreqMax"/><limiter multistage="1" name="GPUFreqMax"/><limiter name="OverLimit"/>
          </scenario><scenario name="LowTemp" tempType="BAT"><limiter name="Charging" value="-1"/></scenario>
          <scenario name="CameraControl"><limiter name="CameraFps" temp="320:340:370:390"/></scenario></scenarios>
        </siop_document>''')
        for name in ('SIPStart', 'AppStart', 'Badge', 'CallStart', 'WakeUp'):
            scenario = ET.SubElement(self.stock.find('scenarios'), 'scenario', name=name, tempType='SKIN')
            ET.SubElement(scenario, 'limiter', name='CPUFreqMax', temp='370:390', value='-1:2092800')
        self.default = ET.fromstring('''<siop_document><scenarios>
          <scenario name="Dex" tempType="SKIN"><limiter name="LimitHrr" temp="430" value="-1:1"/>
            <limiter name="DynamicFpsLevel" temp="430" value="-1:30"/></scenario>
          <scenario name="MultiWindow" tempType="SKIN"><limiter name="LimitHrr" temp="430" value="-1:1"/></scenario>
        </scenarios></siop_document>''')

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            for key, root in [('stock', self.stock), ('defaults', self.default), ('changes', cooler.cooler_policy())]:
                ET.ElementTree(root).write(path / key)
            (path / 'Test.java').write_text("""
import javax.xml.parsers.DocumentBuilderFactory;
import javax.xml.transform.TransformerFactory;
import javax.xml.transform.dom.DOMSource;
import javax.xml.transform.stream.StreamResult;
import moe.foss.onigiri.CoolerPolicy;

class Test {
    public static void main(String[] args) throws Exception {
        var parser = DocumentBuilderFactory.newInstance().newDocumentBuilder();
        var stock = parser.parse("stock");
        var before = stock.getDocumentElement().cloneNode(true);
        var policy = CoolerPolicy.apply(stock, parser.parse("defaults"), parser.parse("changes"));
        if (!before.isEqualNode(stock.getDocumentElement())) throw new AssertionError();
        TransformerFactory.newInstance().newTransformer().transform(new DOMSource(policy), new StreamResult(System.out));
    }
}
""")
            source = ROOT / 'target/b5q/patches/thermal/java/src/moe/foss/onigiri/CoolerPolicy.java'
            subprocess.run(['javac', '-d', '.', source, 'Test.java'], cwd=path, check=True)
            policy = ET.fromstring(subprocess.check_output(['java', 'Test'], cwd=path))
        self.check_safety(policy)
        self.check_limits(policy)
        self.check_floors(policy)

    def check_safety(self, policy):
        for path in ['overheatcontrol', 'modelsettings', "scenarios/scenario[@name='LowTemp']",
                     "scenarios/scenario[@name='CameraControl']", "components/component[@region='JP']",
                     "components/component[@name='CP']/limiter[@region='China']",
                     "components/component[@name='DISPLAY']/limiter[@name='Brightness']"]:
            with self.subTest(path=path):
                self.assertEqual(ET.canonicalize(ET.tostring(policy.find(path))),
                                 ET.canonicalize(ET.tostring(self.stock.find(path))))

    def check_limits(self, policy):
        limiters = (list(policy.find("components/component[@name='CP']"))
                    + policy.findall("scenarios/scenario[@name='Dex']/limiter")
                    + policy.findall("scenarios/scenario[@name='MultiWindow']/limiter"))
        for limiter in limiters:
            if limiter.get('region'):
                continue
            with self.subTest(limiter=limiter.attrib):
                self.assertEqual(final_stage(limiter), (460, 440))
        dex = policy.find("scenarios/scenario[@name='Dex']/limiter[@name='DynamicFpsLevel']")
        self.assertEqual(dex.get('value'), '-1:30')
        launch = policy.find("scenarios/scenario[@name='AppStart']/limiter[@name='CPUFreqMax']")
        self.assertEqual(launch.get('value'), '-1:2841600:2476800:1843200:1843200:1248000')

    def check_floors(self, policy):
        for name, floor in (('CPUFreqMax', '2092800:1843200:1363200:1132800'), ('GPUFreqMax', '550:401:295:220')):
            path = f"components/component[@name='AP']/limiter[@name='{name}']"
            raised = policy.find(path)
            with self.subTest(name=name):
                self.assertEqual(raised.get('temp'), '380:400:420:450')
                self.assertEqual(raised.get('min'), floor)

    def test_unknown_donor_fails_before_writing_a_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            (source / 'siop_default').write_text('<siop_document/>')
            output = source / 'assets/onigiri-cooler.xml'
            with self.assertRaisesRegex(ValueError, 'Unsupported Samsung thermal table'):
                cooler.main(source, output)
            self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
