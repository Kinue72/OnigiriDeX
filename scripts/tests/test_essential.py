#!/usr/bin/env python3
"""Focused host tests. Android loading, Binder hooks and device SELinux still need hardware."""
from pathlib import Path
import base64
import hashlib
import os
import sys
import time
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'onigiri/mods/essential/system/bin/onigiri-essential.sh'


class BootStateTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='essential-boot-test-')
        self.root = Path(self.temp.name)
        self.data = self.root / 'data/system/onigiri-essential'
        self.rom = self.root / 'system/framework/onigiri-essential'
        self.props = self.root / 'props'
        self.props.mkdir()
        (self.root / 'data/misc').mkdir(parents=True)
        for component in ('hma', 'tee', 'brene'):
            (self.rom / component).mkdir(parents=True)
            (self.rom / component / 'version.properties').write_text('version=builtin\ncode=1\nadapter=1\n')
            (self.data / component / 'releases').mkdir(parents=True)
        (self.rom / 'hma-oss.json').write_text('{"configVersion":93,"user":"default"}')
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name, body in {
            'getprop': 'cat "$PROPS/$1" 2>/dev/null || true',
            'setprop': 'printf "%s" "$2" > "$PROPS/$1"',
            'restorecon': ':', 'chown': ':', 'sync': ':',
        }.items():
            p = self.bin / name
            p.write_text('#!/bin/sh\n' + body + '\n')
            p.chmod(0o755)
        log = self.root / 'system/bin/log'
        log.parent.mkdir(parents=True)
        log.write_text('#!/bin/sh\nexit 0\n')
        log.chmod(0o755)
        source = re.sub(r'/(data|system)/', lambda m: str(self.root) + m[0], SCRIPT.read_text())
        self.script = self.root / 'runtime.sh'
        self.script.write_text(source)
        self.env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', PROPS=str(self.props))

    def tearDown(self):
        self.temp.cleanup()

    def prop(self, name, value=None):
        path = self.props / name
        if value is not None:
            path.write_text(value)
        return path.read_text() if path.exists() else ''

    def skip_sleeps(self):
        """Make the script's `sleep` return at once: its loops and retry counts stay real."""
        stub = self.bin / 'sleep'
        stub.write_text('#!/bin/sh\nexit 0\n')
        stub.chmod(0o755)

    def prepare(self):
        subprocess.run(['bash', str(self.script), 'prepare'], env=self.env, check=True, capture_output=True)

    def test_fresh_boot_and_existing_config_are_preserved(self):
        config = self.root / 'data/misc/hide_my_applist_existing/config.json'
        config.parent.mkdir()
        original = '{"configVersion":93,"apps":["com.grabtaxi.driver2"]}'
        config.write_text(original)
        self.prepare()
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'loading')
        self.assertEqual(self.prop('sys.onigiri.hma.enabled'), 'true')
        self.assertEqual(config.read_text(), original)
        # Switch writes affect desired state only, never the current boot snapshot.
        self.prop('persist.sys.onigiri.hma', 'false')
        self.assertEqual(self.prop('sys.onigiri.hma.enabled'), 'true')

    def test_existing_module_choices_default_off(self):
        module = self.root / 'data/adb/modules/hma_oss_zygisk'
        module.mkdir(parents=True)
        self.prepare()
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'off')
        self.prop('persist.sys.onigiri.hma', 'true')
        self.prepare()
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'unavailable')
        self.assertFalse((self.data / 'hma/guard').exists())
        (module / 'disable').touch()
        self.prepare()
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'loading')
        self.assertTrue((module / 'disable').exists())

    def test_completed_legacy_install_is_not_silently_reenabled(self):
        legacy = self.root / 'data/adb/onigiri/rootmods'
        legacy.mkdir(parents=True)
        (legacy / 'hma_oss_zygisk').touch()
        self.prepare()
        self.assertEqual(self.prop('persist.sys.onigiri.hma'), 'false')

    def test_brene_config_is_read_as_data_without_running_shell(self):
        config = self.root / 'data/adb/brene/config.sh'
        config.parent.mkdir(parents=True)
        content = 'config_hide_custom_rom_paths=0\nconfig_hide_addon_d="1"\nconfig_usb_debugging=\nexit 88\n'
        config.write_text(content)
        self.prepare()
        self.assertEqual(self.prop('sys.onigiri.brene.rom_paths'), 'false')
        self.assertEqual(self.prop('sys.onigiri.brene.addon_d'), 'true')
        self.assertEqual(config.read_text(), content)

    def test_guard_disables_retry_without_deleting_configuration(self):
        (self.data / 'hma/guard').touch()
        self.prop('persist.sys.onigiri.hma', 'true')
        self.prepare()
        self.assertEqual(self.prop('persist.sys.onigiri.hma'), 'false')
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'unavailable')
        self.assertEqual(self.prop('sys.onigiri.hma.enabled'), 'false')
        self.assertFalse((self.data / 'hma/guard').exists())

    def test_interrupted_activation_recovers_at_each_boundary(self):
        old, new = 'a' * 64, 'b' * 64
        component = self.data / 'hma'
        for digest in (old, new):
            release = component / 'releases' / digest
            release.mkdir()
            (release / 'version.properties').write_text(f'version={digest[:1]}\ncode=2\nadapter=1\n')
        self.prop('persist.sys.onigiri.hma', 'false')
        for active in (old, new):
            with self.subTest(active=active):
                (component / 'active').write_text(active)
                (component / 'previous').write_text(old)
                (component / 'pending').write_text(new)
                (component / 'trial').touch()
                (component / 'guard').touch()
                self.prepare()
                self.assertEqual((component / 'active').read_text().strip(), old)
                self.assertFalse((component / 'trial').exists())
                self.assertFalse((component / 'pending').exists())
                self.assertTrue((component / 'releases' / new).is_dir())

    def test_update_selects_payload_while_off_and_defers_runtime_validation(self):
        component = self.data / 'hma'
        digest = 'b' * 64
        release = component / 'releases' / digest
        release.mkdir()
        (release / 'version.properties').write_text('version=new\ncode=2\nadapter=1\n')
        (component / 'pending').write_text(digest)
        self.prop('persist.sys.onigiri.hma', 'false')
        self.prepare()
        self.assertFalse((component / 'pending').exists())
        self.assertEqual(self.prop('sys.onigiri.hma.version'), 'new')
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'off')
        self.assertTrue((component / 'trial').exists())
        self.prop('persist.sys.onigiri.hma', 'true')
        self.prepare()
        self.assertEqual((component / 'active').read_text().strip(), digest)
        self.assertTrue((component / 'trial').exists())
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'loading')

    def test_trial_without_previous_override_returns_to_rom(self):
        component = self.data / 'hma'
        (component / 'previous').write_text('')
        (component / 'active').write_text('b' * 64)
        (component / 'trial').touch()
        (component / 'guard').touch()
        self.prop('persist.sys.onigiri.hma', 'false')
        self.prepare()
        self.assertFalse((component / 'active').exists())
        self.assertEqual(self.prop('sys.onigiri.hma.version'), 'builtin')

    def test_recovery_marker_prevents_loading(self):
        (self.data / 'disable').touch()
        self.prepare()
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'unavailable')
        self.assertFalse((self.data / 'hma/guard').exists())

    def test_safemode_properties_prevent_loading(self):
        for prop_name in ('persist.sys.safemode', 'ro.sys.safemode'):
            with self.subTest(prop=prop_name):
                self.prop('persist.sys.safemode', '')
                self.prop('ro.sys.safemode', '')
                self.prop(prop_name, '1')
                self.prepare()
                self.assertEqual(self.prop('sys.onigiri.hma.state'), 'unavailable')
                self.assertFalse((self.data / 'hma/guard').exists())

    def test_malformed_pending_digest_is_ignored(self):
        # A short hex string in pending must not populate pending_version.
        short = 'deadbeef'
        rel = self.data / 'hma/releases' / short
        rel.mkdir()
        (rel / 'version.properties').write_text('version=bad-short\ncode=9\nadapter=1\n')
        (self.data / 'hma/pending').write_text(short)
        # Keep the pending file from being activated by setting guard so prepare inspects pending.
        (self.data / 'hma/guard').touch()
        self.prepare()
        self.assertEqual(self.prop('sys.onigiri.hma.pending_version'), '')

    def test_keybox_refresh_only_skips_on_literal_false(self):
        launcher = self.root / 'system/bin/app_process'
        launcher.write_text('#!/bin/sh\ntouch "$PROPS/app_process.ran"\nexit 0\n')
        launcher.chmod(0o755)
        self.prepare()
        self.prop('persist.sys.onigiri.keybox_update', '0')
        result = subprocess.run(['bash', str(self.script), 'keybox'], env=self.env, capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertTrue((self.props / 'app_process.ran').exists())

    def test_brene_hides_module_mounts_from_apps(self):
        susfs = self.rom / 'brene/susfs'
        susfs.write_text('#!/bin/sh\necho "$*" >> "$PROPS/susfs.calls"\n')
        susfs.chmod(0o755)
        self.prop('persist.sys.onigiri.brene.rom_paths', 'false')
        self.prop('persist.sys.onigiri.brene.addon_d', 'false')
        self.prepare()
        subprocess.run(['bash', str(self.script), 'brene'], env=self.env, check=True, capture_output=True)
        self.assertIn('hide_sus_mnts_for_non_su_procs 1', self.prop('susfs.calls').splitlines())
        self.assertEqual(self.prop('sys.onigiri.brene.state'), 'active')

    def test_failed_brene_probe_rolls_back_on_next_boot(self):
        component = self.data / 'brene'
        old, new = 'a' * 64, 'b' * 64
        for digest, code in ((old, 2), (new, 3)):
            release = component / 'releases' / digest
            release.mkdir()
            (release / 'version.properties').write_text(f'version={code}\ncode={code}\nadapter=1\n')
        probe = component / 'releases' / new / 'susfs'
        probe.write_text('#!/bin/sh\nexit 42\n')
        probe.chmod(0o755)
        (component / 'active').write_text(old)
        (component / 'pending').write_text(new)
        self.prepare()
        result = subprocess.run(['bash', str(self.script), 'brene'], env=self.env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.prop('sys.onigiri.brene.state'), 'unavailable')
        self.assertTrue((component / 'guard').exists())
        self.prepare()
        self.assertEqual((component / 'active').read_text().strip(), old)
        self.assertFalse((component / 'trial').exists())
        self.assertFalse((component / 'guard').exists())
        self.assertEqual(self.prop('sys.onigiri.brene.enabled'), 'false')

    def test_tee_seeds_the_rom_keybox_not_the_payload_one(self):
        (self.rom / 'tee/keybox.xml').write_text('rom-key\n')
        release = self.data / 'tee/releases' / ('c' * 64)
        release.mkdir()
        (release / 'version.properties').write_text('version=next\ncode=2\nadapter=1\n')
        (release / 'target.txt').write_text('com.example\n')
        (release / 'keybox.xml').write_text('feed-key\n')
        (self.data / 'tee/active').write_text('c' * 64)
        for name, body in {'app_process': '#!/bin/sh\nsleep 1\n',
                           'logcat': '#!/bin/sh\necho "Interceptors initialized successfully."\n'}.items():
            stub = self.bin / name
            stub.write_text(body)
            stub.chmod(0o755)
        self.skip_sleeps()
        self.prepare()
        subprocess.run(['bash', str(self.script), 'tee'], env=self.env, check=True, capture_output=True)
        store = self.root / 'data/adb/tricky_store'
        self.assertEqual((store / 'keybox.xml').read_text(), 'rom-key\n')
        self.assertEqual((store / 'target.txt').read_text(), 'com.example\n')
        # The refresh may replace this file later, so the seed is recorded as ours.
        self.assertEqual((self.data / 'keybox/shipped').read_text().strip(),
                         hashlib.sha256(b'rom-key\n').hexdigest())
        # A keybox already in the store is neither replaced nor claimed.
        for name in ('keybox.xml', 'target.txt'):
            (store / name).unlink()
        (self.data / 'keybox/shipped').unlink()
        store.mkdir(parents=True, exist_ok=True)
        (store / 'keybox.xml').write_text('user-key\n')
        self.prop('sys.onigiri.tee.state', 'ready')
        subprocess.run(['bash', str(self.script), 'tee'], env=self.env, check=True, capture_output=True)
        self.assertEqual((store / 'keybox.xml').read_text(), 'user-key\n')
        self.assertFalse((self.data / 'keybox/shipped').exists())

    def assert_manager_rollback(self, previous):
        component = self.data / 'hma'
        old, new = 'a' * 64, 'b' * 64
        (self.rom / 'hma/manager.apk').write_text('1')
        for digest, code in ((old, 2), (new, 3)):
            release = component / 'releases' / digest
            release.mkdir()
            (release / 'version.properties').write_text(f'version={code}\ncode={code}\nadapter=1\n')
            (release / 'manager.apk').write_text(str(code))
        installed = self.root / 'installed.apk'
        installed.write_text('2' if previous else '1')
        self.env['INSTALLED_APK'] = str(installed)
        pm = self.bin / 'pm'
        pm.write_text('''#!/bin/sh
case "$1" in
    path) printf 'package:%s\n' "$INSTALLED_APK";;
    install)
        shift
        downgrade=false
        for arg in "$@"; do
            case "$arg" in -d) downgrade=true;; -r) ;; *) apk=$arg;; esac
        done
        if [ "$(cat "$apk")" -lt "$(cat "$INSTALLED_APK")" ] && [ "$downgrade" != true ]; then
            echo 'Failure [INSTALL_FAILED_VERSION_DOWNGRADE]'
            exit 1
        fi
        cp "$apk" "$INSTALLED_APK"
        echo install >> "$INSTALLED_APK.log"
        echo Success;;
esac
''')
        pm.chmod(0o755)
        self.skip_sleeps()
        for name in ('tee', 'brene'):
            self.prop(f'persist.sys.onigiri.{name}', 'false')
        config = self.root / 'data/misc/hide_my_applist_existing/config.json'
        config.parent.mkdir()
        original = '{"configVersion":93,"apps":["com.grabtaxi.driver2"]}'
        config.write_text(original)
        if previous:
            (component / 'active').write_text(old)
        (component / 'pending').write_text(new)
        self.prepare()

        def boot_complete():
            subprocess.run(['bash', str(self.script), 'boot-complete'], env=self.env,
                           check=True, capture_output=True, timeout=30)

        boot_complete()
        self.assertEqual(installed.read_text(), '3')
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'ready')
        # No loader reports Active: the trial fails and its guard must remain armed.
        self.assertTrue((component / 'guard').exists())
        self.prepare()
        self.assertFalse((component / 'trial').exists())
        self.assertEqual(self.prop('sys.onigiri.hma.enabled'), 'false')
        self.prop('persist.sys.onigiri.hma', 'true')
        self.prepare()
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'loading')
        boot_complete()
        self.assertEqual(installed.read_text(), '2' if previous else '1')
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'ready')
        self.assertEqual(config.read_text(), original)
        # The next boot leaves an identical manager in place.
        self.prop('sys.onigiri.hma.state', 'loading')
        boot_complete()
        self.assertEqual(Path(str(installed) + '.log').read_text().splitlines(), ['install', 'install'])

    def test_hma_rollback_restores_previous_manager(self):
        self.assert_manager_rollback(previous=True)

    def test_hma_rollback_restores_bundled_manager(self):
        self.assert_manager_rollback(previous=False)

    def test_stalled_manager_is_bounded_and_other_trials_are_accepted(self):
        (self.rom / 'hma/manager.apk').write_text('manager')
        self.prepare()
        for name in ('tee', 'brene'):
            self.prop(f'sys.onigiri.{name}.state', 'active')
            (self.data / name / 'guard').touch()
            (self.data / name / 'trial').touch()
        # Shorten the command deadlines, but use a real timeout and a real blocked process.
        timeout = self.bin / 'timeout'
        timeout.write_text('#!/bin/sh\nshift 3\nexec ' + shutil.which('timeout') + ' -k 0.1 0.1 "$@"\n')
        timeout.chmod(0o755)
        pm = self.bin / 'pm'
        pm.write_text('#!/bin/sh\necho "$1" >> "$PROPS/pm.calls"\n/bin/sleep 2\n'
                      'touch "$PROPS/pm.finished"\necho Success\n')
        pm.chmod(0o755)
        self.skip_sleeps()
        subprocess.run(['bash', str(self.script), 'boot-complete'], env=self.env,
                       check=True, capture_output=True, timeout=10)
        self.assertEqual(self.prop('sys.onigiri.hma.state'), 'unavailable')
        self.assertEqual(self.prop('pm.calls').splitlines(), ['path', 'install'])
        self.assertFalse((self.props / 'pm.finished').exists())
        self.assertTrue((self.data / 'hma/guard').exists())
        for name in ('tee', 'brene'):
            self.assertFalse((self.data / name / 'guard').exists())
            self.assertFalse((self.data / name / 'trial').exists())

    def test_a_broken_supplied_keybox_stops_the_build(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('build_essential', ROOT / 'scripts/build_essential.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory(prefix='keybox-') as temp:
            supplied = Path(temp) / 'tee-keybox.xml'
            supplied.write_text('<AndroidAttestation>')
            with self.assertRaises(ValueError):
                module.supplied_keybox(Path(temp))
            # Shaped like a keybox but with nothing to attest with.
            supplied.write_text('<AndroidAttestation><Keybox><Key algorithm="ecdsa"/></Keybox></AndroidAttestation>')
            with self.assertRaises(ValueError):
                module.supplied_keybox(Path(temp))

    def test_keybox_refresh_is_skipped_when_switched_off(self):
        launcher = self.root / 'system/bin/app_process'
        launcher.write_text('#!/bin/sh\ntouch "$PROPS/app_process.ran"\nexit 0\n')
        launcher.chmod(0o755)
        self.prepare()
        self.prop('persist.sys.onigiri.keybox_update', 'false')
        result = subprocess.run(['bash', str(self.script), 'keybox'], env=self.env, capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertFalse((self.props / 'app_process.ran').exists())
        self.prop('persist.sys.onigiri.keybox_update', 'true')
        result = subprocess.run(['bash', str(self.script), 'keybox'], env=self.env, capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertTrue((self.props / 'app_process.ran').exists())

    def test_a_failed_fetch_asks_for_one_more_attempt(self):
        launcher = self.root / 'system/bin/app_process'
        # The daemon reports itself active; the fetcher reports failure through its property,
        # which is what a killed or unlaunchable fetcher would never do.
        launcher.write_text('#!/bin/sh\n'
                            'case "$*" in\n'
                            '  *TEESimulator*) printf active > "$PROPS/sys.onigiri.tee.state"; exit 0;;\n'
                            'esac\n'
                            'printf unavailable > "$PROPS/sys.onigiri.keybox.state"\n')
        launcher.chmod(0o755)
        (self.bin / 'logcat').write_text('#!/bin/sh\necho "Interceptors initialized successfully."\n')
        (self.bin / 'logcat').chmod(0o755)
        (self.rom / 'tee/keybox.xml').write_text('rom-key\n')
        (self.rom / 'tee/target.txt').write_text('com.example\n')
        self.skip_sleeps()
        self.prepare()
        self.prop('sys.onigiri.tee.state', 'ready')
        subprocess.run(['bash', str(self.script), 'tee'], env=self.env, check=True, capture_output=True)
        # The refresh runs beside the daemon, so give it a moment to finish.
        for _ in range(50):
            if self.prop('sys.onigiri.keybox.retry') == 'requested':
                break
            time.sleep(0.1)
        self.assertEqual(self.prop('sys.onigiri.keybox.retry'), 'requested')
        # A run that starts from the retry clears the flag, so it cannot loop.
        self.prop('sys.onigiri.keybox.state', 'updated')
        subprocess.run(['bash', str(self.script), 'keybox'], env=self.env, check=True, capture_output=True)
        self.assertEqual(self.prop('sys.onigiri.keybox.retry'), '')

    def test_a_pending_retry_honours_the_switch(self):
        launcher = self.root / 'system/bin/app_process'
        launcher.write_text('#!/bin/sh\ntouch "$PROPS/app_process.ran"\n')
        launcher.chmod(0o755)
        # The user turns the refresh off while the retry waits for data.
        (self.bin / 'sleep').write_text('#!/bin/sh\nprintf false > "$PROPS/persist.sys.onigiri.keybox_update"\n')
        (self.bin / 'sleep').chmod(0o755)
        self.prepare()
        subprocess.run(['bash', str(self.script), 'keybox', 'delayed'], env=self.env,
                       check=True, capture_output=True)
        self.assertFalse((self.props / 'app_process.ran').exists())

    def test_update_marks_checking_even_when_java_cannot_start(self):
        launcher = self.root / 'system/bin/app_process'
        launcher.write_text('#!/bin/sh\n[ "$(getprop sys.onigiri.hma.update)" = checking ] || exit 99\nexit 41\n')
        launcher.chmod(0o755)
        for _ in range(2):
            self.prop('sys.onigiri.hma.update', 'requested')
            result = subprocess.run(['bash', str(self.script), 'update', 'hma'], env=self.env, capture_output=True)
            self.assertEqual(result.returncode, 41)
            # Init can now turn checking into error when this service stops.
            self.assertEqual(self.prop('sys.onigiri.hma.update'), 'checking')


class FetchKeyboxTest(unittest.TestCase):
    """The release step that replaced the hand-set secret."""

    KEYBOX = (b'<?xml version="1.0"?><AndroidAttestation><Keybox DeviceID="test">'
              b'<Key algorithm="ecdsa"><PrivateKey>-----BEGIN PRIVATE KEY-----</PrivateKey>'
              b'<Certificate>-----BEGIN CERTIFICATE-----</Certificate></Key></Keybox>'
              b'</AndroidAttestation>')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='keybox-fetch-test-')
        self.root = Path(self.temp.name)
        self.target = self.root / 'onigiri/mods/essential/tee-keybox.xml'
        self.mirror = self.root / 'mirror'
        self.mirror.write_bytes(base64.b64encode(self.KEYBOX) + b'\n')
        self.env = {**os.environ, 'KEYBOX_URL': self.mirror.as_uri()}
        self.env.pop('TEE_KEYBOX', None)

    def tearDown(self):
        self.temp.cleanup()

    def fetch(self, env=None):
        return subprocess.run([sys.executable, str(ROOT / 'scripts/fetch_keybox.py'), str(self.target)],
                              env=self.env if env is None else env, capture_output=True, text=True)

    def test_writes_the_key_the_mirror_serves(self):
        result = self.fetch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_bytes(), self.KEYBOX)
        self.assertIn(str(self.mirror), result.stdout)

    def test_the_secret_wins_over_the_mirror(self):
        pinned = self.KEYBOX.replace(b'ecdsa', b'rsa')
        env = {**self.env, 'KEYBOX_URL': (self.root / 'unreachable').as_uri(),
               'TEE_KEYBOX': base64.b64encode(pinned).decode()}
        result = self.fetch(env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_bytes(), pinned)
        self.assertIn('TEE_KEYBOX', result.stdout)

    def test_a_blank_secret_falls_through_to_the_mirror(self):
        env = {**self.env, 'TEE_KEYBOX': '  \n'}
        result = self.fetch(env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_bytes(), self.KEYBOX)
        self.assertIn(str(self.mirror), result.stdout)

    def test_a_failed_fetch_keeps_the_previous_file(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b'previous')
        self.mirror.write_bytes(b'<AndroidAttestation> is not base64')
        result = self.fetch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not base64', result.stderr)
        self.assertEqual(self.target.read_bytes(), b'previous')

    def test_something_that_is_not_a_keybox_is_refused(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b'previous')
        self.mirror.write_bytes(base64.b64encode(b'<AndroidAttestation></AndroidAttestation>'))
        result = self.fetch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing', result.stderr)
        self.assertEqual(self.target.read_bytes(), b'previous')


class JavaTest(unittest.TestCase):
    def test_updaters_and_loader_wait(self):
        with tempfile.TemporaryDirectory(prefix='essential-javac-') as classes:
            # The production readiness loop runs unchanged except for a virtual one-second sleep.
            loader = ROOT / 'onigiri/mods/essential/java/moe/foss/onigiri/HmaLoader.java'
            virtual_loader = Path(classes) / 'HmaLoader.java'
            virtual_loader.write_text(loader.read_text().replace('Thread.sleep(1000);', 'android.os.SystemProperties.tick();'))
            sources = [p for p in sorted((ROOT / 'onigiri/mods/essential/java').glob('**/*.java')) if p != loader]
            subprocess.run(['javac', '--release', '8', '-Xlint:-options', '-d', classes, *map(str, sources),
                            str(virtual_loader), str(ROOT / 'scripts/tests/SystemProperties.java'),
                            str(ROOT / 'scripts/tests/HmaLoaderWaitTest.java'),
                            str(ROOT / 'scripts/tests/EssentialUpdateTest.java'),
                            str(ROOT / 'scripts/tests/KeyboxUpdateTest.java')], check=True)
            subprocess.run(['java', '-ea', '-cp', classes, 'moe.foss.onigiri.EssentialUpdateTest', str(ROOT)], check=True)
            subprocess.run(['java', '-ea', '-cp', classes, 'moe.foss.onigiri.KeyboxUpdateTest', str(ROOT)], check=True)
            subprocess.run(['java', '-ea', '-cp', classes, 'moe.foss.onigiri.HmaLoaderWaitTest'], check=True)


if __name__ == '__main__':
    unittest.main()
