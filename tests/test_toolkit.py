import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import common
import control
import install
import session

BASE_CONFIG = {'version': 1, 'user': 'tester', 'uid': 1001, 'home': '/home/tester',
               'display': 99, 'vt': 2, 'vnc_port': 15900, 'web_port': 16080}
ACCOUNT = SimpleNamespace(pw_uid=1001, pw_dir='/home/tester')


class ConfigTests(unittest.TestCase):
    def validated(self, config):
        with patch.object(common.pwd, 'getpwnam', return_value=ACCOUNT), patch.object(Path, 'is_dir', return_value=True):
            return common.validate(config)

    def test_valid_config_and_unit(self):
        with patch.object(common.pwd, 'getpwnam', return_value=ACCOUNT), patch.object(Path, 'is_dir', return_value=True):
            unit = common.unit_text(BASE_CONFIG)
        for expected in ('User=tester', 'PAMName=login', 'Type=notify', 'TTYPath=/dev/tty2',
                         'KillMode=control-group', 'UMask=0077', 'Restart=no', '_activate', '_restore-seat'):
            self.assertIn(expected, unit)
        self.assertNotIn('/home/ubuntu', unit)
        self.assertNotIn('PrivateTmp=', unit)

    def test_invalid_values_fail(self):
        for field, value in [('display', 0), ('display', 200), ('vt', 1), ('vt', True),
                             ('vnc_port', 22), ('web_port', 15900), ('user', 'x\nExecStart=/bin/sh'),
                             ('home', '/root'), ('uid', 0)]:
            config = {**BASE_CONFIG, field: value}
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.validated(config)

    def test_root_not_accepted(self):
        with patch.object(common.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=0, pw_dir='/root')):
            with self.assertRaises(ValueError):
                common.validate({**BASE_CONFIG, 'uid': 0, 'home': '/root'})


class PrivateFileTests(unittest.TestCase):
    def test_private_write_and_binary_read(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp)/'secret'
            common.write_private(file, 'secret')
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
            self.assertEqual(common.safe_read(file, owner=os.getuid(), private=True), 'secret')
            file.write_bytes(b'\xff\x00')
            self.assertEqual(common.safe_read(file, owner=os.getuid(), private=True, binary=True), b'\xff\x00')

    def test_symlink_rejected_without_modifying_target(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp)/'real'
            file.write_text('unchanged')
            link = Path(temp)/'link'
            link.symlink_to(file)
            with self.assertRaises(OSError):
                common.write_private(link, 'bad')
            with self.assertRaises(OSError):
                common.safe_read(link)
            self.assertEqual(file.read_text(), 'unchanged')

    def test_hardlink_not_truncated(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp)/'real'
            file.write_text('unchanged')
            link = Path(temp)/'link'
            os.link(file, link)
            with self.assertRaises(RuntimeError):
                common.write_private(link, 'bad')
            self.assertEqual(file.read_text(), 'unchanged')

    def test_public_password_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp)/'secret'
            file.write_text('secret')
            file.chmod(0o644)
            with self.assertRaises(RuntimeError):
                common.safe_read(file, owner=os.getuid(), private=True)


class ConflictTests(unittest.TestCase):
    @patch.object(common, 'run')
    @patch.object(common, 'sessions')
    def test_existing_desktop_rejected(self, sessions, run):
        sessions.return_value = [{'Id': 'other', 'Type': 'wayland', 'Class': 'user', 'State': 'active'}]
        with self.assertRaises(RuntimeError):
            common.no_desktop_conflict(BASE_CONFIG)
        run.assert_not_called()

    @patch.object(common, 'run')
    @patch.object(common, 'sessions')
    def test_own_session_allowed_other_tty_refused(self, sessions, run):
        run.return_value = SimpleNamespace(returncode=1)
        sessions.return_value = [{'Id': 'ours', 'Type': 'x11', 'Class': 'user', 'State': 'active',
                                 'Seat': 'seat0', 'VTNr': '2'}]
        common.no_desktop_conflict(BASE_CONFIG, 'ours')
        with self.assertRaises(RuntimeError):
            common.no_desktop_conflict(BASE_CONFIG, 'different')

    @patch.object(common, 'run')
    @patch.object(common, 'sessions', return_value=[])
    def test_other_uu_process_refused(self, _sessions, run):
        run.return_value = SimpleNamespace(returncode=0)
        with self.assertRaises(RuntimeError):
            common.no_desktop_conflict(BASE_CONFIG)

    def test_occupied_port_refused(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            config = {**BASE_CONFIG, 'vnc_port': sock.getsockname()[1]}
            with patch.object(Path, 'exists', return_value=True), patch.object(os.path, 'lexists', return_value=False):
                with self.assertRaises(OSError):
                    common.free_resources(config)

    @patch.object(session, 'run')
    def test_listener_must_be_loopback(self, run):
        child = SimpleNamespace(poll=lambda: None)
        run.return_value = SimpleNamespace(stdout='LISTEN 0 32 127.0.0.1:15900 0.0.0.0:*\n')
        session.verify_loopback(15900, child)
        for address in ('0.0.0.0:15900', '[::]:15900', '*:15900'):
            run.return_value.stdout = 'LISTEN 0 32 '+address+' *:*\n'
            with self.assertRaises(RuntimeError):
                session.verify_loopback(15900, child)


class EnvironmentTests(unittest.TestCase):
    @patch.object(session, 'run')
    @patch.object(session, 'manager_values')
    def test_restore_only_our_unchanged_values(self, values, run):
        values.return_value = {'DISPLAY': ':99', 'XAUTHORITY': '/new/desktop', 'XDG_SEAT': 'seat0'}
        session.restore_manager({'DISPLAY': ':1', 'XAUTHORITY': '/old'},
                                {'DISPLAY': ':99', 'XAUTHORITY': '/ours', 'XDG_SEAT': 'seat0'})
        self.assertEqual(run.call_args_list[0].args[0],
                         ['/usr/bin/systemctl', '--user', 'set-environment', 'DISPLAY=:1'])
        self.assertEqual(run.call_args_list[1].args[0],
                         ['/usr/bin/systemctl', '--user', 'unset-environment', 'XDG_SEAT'])

    @patch.object(session, 'run')
    def test_manager_quoting(self, run):
        run.return_value = SimpleNamespace(stdout="DISPLAY=:1\nXAUTHORITY='/a path/auth'\nPATH=/bin\n")
        self.assertEqual(session.manager_values(), {'DISPLAY': ':1', 'XAUTHORITY': '/a path/auth'})


class ActivationTests(unittest.TestCase):
    @patch.object(control, 'write_private')
    @patch.object(control, 'private_directory')
    @patch.object(control, 'properties', return_value={'Active': 'yes'})
    @patch.object(control, 'active_seat', return_value='previous')
    @patch.object(control, 'sessions')
    @patch.object(control, 'run')
    @patch.object(control, 'require_root')
    def test_only_exact_service_session_activated(self, _root, run, sessions, _active, _props, _directory, write):
        run.return_value = SimpleNamespace(stdout='123\n')
        ours = {'Id': 'new', 'User': '1001', 'VTNr': '2', 'Seat': 'seat0', 'Type': 'x11',
                'Remote': 'no', 'Leader': '123', 'Class': 'user'}
        sessions.return_value = [ours, {'Id': 'previous', 'Type': 'tty'}]
        control.activate(BASE_CONFIG)
        run.assert_any_call(['/usr/bin/loginctl', 'activate', 'new'])
        self.assertEqual(json.loads(write.call_args.args[1]), {'previous': 'previous', 'ours': 'new'})
        ours['Leader'] = '999'
        run.reset_mock()
        with self.assertRaises(RuntimeError):
            control.activate(BASE_CONFIG)
        self.assertEqual(run.call_count, 1)

    @patch.object(control, 'run')
    @patch.object(control, 'require_root')
    def test_seat_restore_does_not_steal_new_desktop(self, _root, run):
        with tempfile.TemporaryDirectory() as temp:
            saved = Path(temp)/'seat.json'
            common.write_private(saved, json.dumps({'previous': 'old', 'ours': 'ours'}))
            with patch.object(control, 'SAVED_SEAT', saved), patch.object(control, 'active_seat', return_value='new-user-desktop'), \
                 patch.object(control, 'safe_read', return_value=saved.read_text()):
                control.restore_seat()
            run.assert_not_called()
            self.assertFalse(saved.exists())


class PackageTests(unittest.TestCase):
    def test_systemd_unit_syntax(self):
        import subprocess
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(common.pwd, 'getpwnam', return_value=ACCOUNT), patch.object(Path, 'is_dir', return_value=True):
                text = common.unit_text(BASE_CONFIG)
            file = Path(temp)/common.UNIT
            file.write_text(text)
            result = subprocess.run(['/usr/bin/systemd-analyze', 'verify', str(file)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_version_metadata_and_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            package = Path(temp)/'official.deb'
            package.write_bytes(b'fake-deb-for-metadata-test')
            output = 'Package: uuyc\nVersion: 4.48.7.27441-1\nArchitecture: amd64\nDepends: libc6\n'
            with patch.object(install, 'run', return_value=SimpleNamespace(stdout=output)):
                result = install.check_deb(package)
            self.assertEqual(result['sha256'], hashlib.sha256(package.read_bytes()).hexdigest())
            self.assertFalse(result['publisherSignatureVerified'])
            with patch.object(install, 'run', return_value=SimpleNamespace(stdout=output.replace('amd64', 'arm64'))):
                with self.assertRaises(RuntimeError):
                    install.check_deb(package)

    def test_build_whitelist_and_sensitive_exclusions(self):
        import build
        names = set(build.FILES)
        self.assertIn('README.md', names)
        self.assertIn('README.zh-CN.md', names)
        self.assertNotIn('artifacts/uuyc.deb', names)
        self.assertFalse(any(value.endswith(('.log', '.deb', '.png', '.enc', '.key')) for value in names))
        for name in names:
            self.assertTrue((ROOT/name).is_file(), name)
        source = (ROOT/'session.py').read_text()
        self.assertIn("'-noipv6', '-rfbportv6', '-1'", source)
        self.assertIn("'-nolisten', 'tcp'", source)
        for forbidden in ('/home/ubuntu', 'accounts.enc', 'id_rsa', 'targetDeviceId', 'vault.key'):
            for name in ('common.py', 'control.py', 'install.py', 'session.py', 'README.md', 'README.zh-CN.md'):
                self.assertNotIn(forbidden, (ROOT/name).read_text())

    def test_readme_language_links_and_commands_match(self):
        import re
        english = (ROOT/'README.md').read_text()
        chinese = (ROOT/'README.zh-CN.md').read_text()
        for text in (english, chinese):
            navigation = text.splitlines()[2]
            self.assertIn('(README.md)', navigation)
            self.assertIn('(README.zh-CN.md)', navigation)
            self.assertNotIn('uu-headless-login-dist/', text)

        def commands(text):
            blocks = re.findall(r'```bash\n(.*?)\n```', text, re.DOTALL)
            return [[line.split(' #', 1)[0].rstrip() for line in block.splitlines()] for block in blocks]

        self.assertEqual(commands(english), commands(chinese))

    def test_installer_has_no_auto_start_or_boot_enable(self):
        source = (ROOT/'install.py').read_text()
        self.assertNotIn("'systemctl', 'start'", source)
        self.assertNotIn("'/usr/bin/systemctl', 'start'", source)
        self.assertNotIn("'/usr/bin/systemctl', 'enable'", source)


if __name__ == '__main__':
    unittest.main()
