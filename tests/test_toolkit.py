import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from contextlib import ExitStack, redirect_stdout
import io
import subprocess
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
BACKGROUND_CONFIG = {**BASE_CONFIG, 'mode': 'background', 'vt': None}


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
                control.restore_seat(BASE_CONFIG)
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


class BackgroundConfigTests(unittest.TestCase):
    def test_legacy_config_and_explicit_background(self):
        with patch.object(common.pwd, 'getpwnam', return_value=ACCOUNT), patch.object(Path, 'is_dir', return_value=True):
            self.assertFalse(common.is_background(common.validate(BASE_CONFIG)))
            self.assertIsNone(common.make_config('tester', mode='background')['vt'])
            self.assertEqual(common.make_config('tester')['vt'], 2)
            for config in ({**BASE_CONFIG, 'mode': 'unknown'}, {**BASE_CONFIG, 'mode': 'background'}):
                with self.assertRaises(ValueError):
                    common.validate(config)
            with self.assertRaises(ValueError):
                common.make_config('tester', vt=2, mode='background')
        self.assertNotEqual(common.user_directory(BASE_CONFIG), common.user_directory(BACKGROUND_CONFIG))

    def test_user_unit_has_no_seat_operations(self):
        with patch.object(common.pwd, 'getpwnam', return_value=ACCOUNT), patch.object(Path, 'is_dir', return_value=True):
            text = common.unit_text(BACKGROUND_CONFIG)
        for forbidden in ('PAMName=', 'TTYPath=', 'StandardInput=tty', 'TTYReset=', 'XDG_SEAT=',
                          'XDG_VTNR=', 'XDG_SESSION_ID=', '_activate', '_restore-seat', 'ExecStartPost=', 'User='):
            self.assertFalse(any(line.startswith(forbidden) for line in text.splitlines()), forbidden)
        self.assertIn('ConditionUser=tester', text)
        self.assertIn('NotifyAccess=all', text)
        self.assertIn('KillMode=control-group', text)
        self.assertIn('Restart=no', text)
        self.assertIn('--background-launch', text)
        self.assertEqual(common.unit_path(BACKGROUND_CONFIG), Path('/etc/systemd/user')/common.BACKGROUND_UNIT)
        with tempfile.TemporaryDirectory() as temp:
            unit = Path(temp)/common.BACKGROUND_UNIT
            unit.write_text(text)
            result = subprocess.run(['/usr/bin/systemd-analyze', '--user', 'verify', str(unit)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_background_does_not_require_seat_or_tty(self):
        with patch.object(Path, 'read_text', return_value='ID=ubuntu\nVERSION_ID="24.04"\n'), \
             patch.object(Path, 'is_dir', return_value=True), patch.object(common, 'run', return_value=SimpleNamespace(stdout='amd64\n')) as run, \
             patch.object(common, 'properties') as props:
            common.check_host(BACKGROUND_CONFIG)
            props.assert_not_called()
            self.assertEqual(run.call_count, 1)
        with patch.object(Path, 'exists', side_effect=AssertionError('TTY must not be inspected')), \
             patch.object(os.path, 'lexists', return_value=False), patch.object(socket, 'socket'):
            common.free_resources(BACKGROUND_CONFIG)

    def test_background_allows_desktop_but_not_uu(self):
        with patch.object(common, 'sessions', side_effect=AssertionError('Must not reject existing desktop')), \
             patch.object(common.os, 'geteuid', return_value=1001), patch.object(common, 'run') as run:
            run.side_effect = [SimpleNamespace(returncode=1), SimpleNamespace(returncode=0, stdout='inactive\n')]
            common.no_desktop_conflict(BACKGROUND_CONFIG)
            run.side_effect = [SimpleNamespace(returncode=0)]
            with self.assertRaises(RuntimeError):
                common.no_desktop_conflict(BACKGROUND_CONFIG)
            run.side_effect = [SimpleNamespace(returncode=1), SimpleNamespace(returncode=0, stdout='activating\n')]
            with self.assertRaisesRegex(RuntimeError, 'competing instance'):
                common.no_desktop_conflict(BACKGROUND_CONFIG)

    def test_other_mode_busy_or_unknown_is_rejected(self):
        with patch.object(common, 'run', return_value=SimpleNamespace(returncode=0, stdout='inactive\n')) as run:
            common.no_other_mode(BACKGROUND_CONFIG)
            self.assertEqual(run.call_count, 2)
            for value in ('active', 'activating', 'deactivating', ''):
                run.return_value.stdout = value
                with self.assertRaises(RuntimeError):
                    common.no_other_mode(BACKGROUND_CONFIG)

    def test_background_install_never_invokes_apt_or_installer(self):
        with ExitStack() as stack:
            stack.enter_context(patch.object(os, 'geteuid', return_value=0))
            stack.enter_context(patch.object(os.path, 'lexists', return_value=False))
            stack.enter_context(patch.object(Path, 'is_dir', return_value=True))
            for name in ('check_host', 'no_desktop_conflict', 'no_other_mode', 'free_resources',
                         'verify_sources', 'background_requirements', 'confirm_install'):
                stack.enter_context(patch.object(install, name))
            write = stack.enter_context(patch.object(install, 'write_toolkit'))
            run = stack.enter_context(patch.object(install, 'run', side_effect=AssertionError('Unexpected external command')))
            external = stack.enter_context(patch.object(subprocess, 'run', side_effect=AssertionError('Unexpected external command')))
            install.install(SimpleNamespace(), BACKGROUND_CONFIG)
            write.assert_called_once_with(BACKGROUND_CONFIG)
            run.assert_not_called()
            external.assert_not_called()

    def test_write_background_toolkit_only_reloads_target_user(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            root = Path(temp)
            scripts = root/'scripts'
            config_path = root/'config'/'config.json'
            unit = root/common.BACKGROUND_UNIT
            stack.enter_context(patch.object(install, 'INSTALL_DIR', scripts))
            stack.enter_context(patch.object(install, 'CONFIG', config_path))
            stack.enter_context(patch.object(install, 'unit_path', return_value=unit))
            stack.enter_context(patch.object(install, 'unit_text', return_value='[Service]\nStandardInput=null\n'))
            stack.enter_context(patch.object(common.os, 'geteuid', return_value=1001))
            symlink = stack.enter_context(patch.object(install.os, 'symlink'))
            run = stack.enter_context(patch.object(install, 'run'))
            previous_umask = os.umask(0o022)
            stack.callback(os.umask, previous_umask)
            stack.enter_context(redirect_stdout(io.StringIO()))
            install.write_toolkit(BACKGROUND_CONFIG)
            self.assertEqual(json.loads(config_path.read_text())['mode'], 'background')
            self.assertTrue(unit.exists())
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][-2:], ['--user', 'daemon-reload'])
            symlink.assert_called_once()

    def test_missing_official_or_dependencies_are_reported_only(self):
        with patch.object(install, 'installed_package', return_value=None), patch.object(install, 'check_user_manager') as manager:
            with self.assertRaisesRegex(RuntimeError, 'installed separately'):
                install.background_requirements(BACKGROUND_CONFIG)
            manager.assert_not_called()
        with patch.object(install, 'installed_package', side_effect=lambda name: None if name == 'xvfb' else '1'), \
             patch.object(Path, 'is_file', return_value=True), patch.object(install, 'check_user_manager') as manager:
            with self.assertRaisesRegex(RuntimeError, 'xvfb'):
                install.background_requirements(BACKGROUND_CONFIG)
            manager.assert_not_called()


class BackgroundSessionTests(unittest.TestCase):
    def test_child_environment_is_private_and_does_not_mutate_source(self):
        source = {key: 'host' for key in common.HOST_SESSION_KEYS}
        source.update(DISPLAY=':0', XAUTHORITY='/host/auth', DBUS_SESSION_BUS_ADDRESS='unix:path=/tmp/private-bus',
                      NOTIFY_SOCKET='/notify', UU_BACKGROUND_SESSION='1')
        before = source.copy()
        result = common.child_environment(BACKGROUND_CONFIG, source)
        self.assertEqual(source, before)
        for key in common.HOST_SESSION_KEYS:
            self.assertNotIn(key, result)
        self.assertNotIn('NOTIFY_SOCKET', result)
        self.assertEqual(result['DISPLAY'], ':99')
        self.assertEqual(result['QT_QPA_PLATFORM'], 'xcb')
        self.assertEqual(result['DBUS_SESSION_BUS_ADDRESS'], 'unix:path=/tmp/private-bus')
        self.assertEqual(result['XDG_RUNTIME_DIR'], '/run/user/1001')
        self.assertIn('uu-headless-login-background', result['XAUTHORITY'])
        with self.assertRaises(RuntimeError):
            common.child_environment(BACKGROUND_CONFIG, {})

    def test_background_entrypoint_requires_private_bus(self):
        for arguments, environment in [([], {}), (['--background-child'], {}),
                (['--background-child'], {'UU_BACKGROUND_SESSION': '1', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/run/user/1001/bus'})]:
            with patch.object(sys, 'argv', ['session.py', *arguments]), patch.dict(os.environ, environment, clear=True), \
                 patch.object(session, 'load_config', return_value=BACKGROUND_CONFIG), patch.object(os, 'getuid', return_value=1001), \
                 patch.object(session.subprocess, 'Popen') as spawn:
                with self.assertRaises(RuntimeError):
                    session.main()
                spawn.assert_not_called()

    def test_failed_background_start_cleans_children_without_manager_restore(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            uid = os.getuid()
            config = {**BACKGROUND_CONFIG, 'uid': uid, 'home': temp}
            stack.enter_context(patch.object(sys, 'argv', ['session.py', '--background-child']))
            stack.enter_context(patch.dict(os.environ, {'UU_BACKGROUND_SESSION': '1',
                        'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/tmp/private-bus'}, clear=True))
            stack.enter_context(patch.object(session, 'load_config', return_value=config))
            for module, name in ((session, 'no_desktop_conflict'), (session, 'no_other_mode'), (common, 'free_resources')):
                stack.enter_context(patch.object(module, name))
            stack.enter_context(patch.object(session, 'desktop_baseline', return_value={'tty': 'tty7', 'seats': {}, 'manager': {}}))
            run = stack.enter_context(patch.object(session, 'run'))
            process = MagicMock()
            process.poll.return_value = 1
            spawn = stack.enter_context(patch.object(session.subprocess, 'Popen', return_value=process))
            stack.enter_context(patch.object(session.ctypes.util, 'find_library', return_value='libX11.so'))
            stack.enter_context(patch.object(session.ctypes, 'CDLL', return_value=MagicMock()))
            stack.enter_context(patch.object(session.signal, 'signal'))
            previous_umask = os.umask(0o077)
            stack.callback(os.umask, previous_umask)
            restore = stack.enter_context(patch.object(session, 'restore_manager'))
            notify = stack.enter_context(patch.object(session, 'notify'))
            with self.assertRaisesRegex(RuntimeError, 'Xvfb exited'):
                session.main()
            process.wait.assert_called_once()
            restore.assert_not_called()
            notify.assert_not_called()
            self.assertEqual(spawn.call_count, 1)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][0], '/usr/bin/xauth')
            self.assertNotIn('XDG_SEAT', spawn.call_args.kwargs['env'])
            self.assertEqual(spawn.call_args.kwargs['env']['DBUS_SESSION_BUS_ADDRESS'], 'unix:path=/tmp/private-bus')

    def test_private_bus_launcher_clears_host_identity_and_no_fallback(self):
        source = {key: 'host' for key in common.HOST_SESSION_KEYS}
        source.update(DISPLAY=':0', XAUTHORITY='/host/auth', DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/1001/bus')
        with patch.dict(os.environ, source, clear=True), patch.object(os, 'getuid', return_value=1001), \
             patch.object(session, 'no_desktop_conflict'), patch.object(session, 'no_other_mode'), \
             patch.object(os, 'execve', side_effect=OSError('exec failed')) as execute:
            with self.assertRaisesRegex(OSError, 'exec failed'):
                session.private_bus_launch(BACKGROUND_CONFIG)
            self.assertEqual(os.environ['DISPLAY'], ':0')
            self.assertEqual(execute.call_count, 1)
            executable, args, environment = execute.call_args.args
            self.assertEqual(executable, '/usr/bin/dbus-run-session')
            self.assertIn('--background-child', args)
            for key in (*common.HOST_SESSION_KEYS, 'DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS'):
                self.assertNotIn(key, environment)

    def test_background_never_publishes_manager_environment(self):
        with patch.object(session, 'manager_values') as values, patch.object(session, 'run') as run, \
             patch.object(session, 'write_private') as write:
            self.assertEqual(session.publish_manager(BACKGROUND_CONFIG, Path('/unused'), None), (None, {}))
            values.assert_not_called()
            run.assert_not_called()
            write.assert_not_called()

    def test_seat_publish_failure_still_attempts_scoped_recovery(self):
        with patch.object(session, 'manager_values', return_value={'DISPLAY': ':0'}), \
             patch.object(session, 'write_private'), patch.object(session, 'run', side_effect=RuntimeError('publish failed')), \
             patch.object(session, 'restore_manager') as restore:
            with self.assertRaisesRegex(RuntimeError, 'publish failed'):
                session.publish_manager(BASE_CONFIG, Path('/unused'), 'session-test')
            restore.assert_called_once_with({'DISPLAY': ':0'}, common.user_environment(BASE_CONFIG, 'session-test'))

    def test_baseline_records_actual_tty_and_only_display_environment(self):
        def output(args, **_kwargs):
            if 'list-seats' in args:
                return SimpleNamespace(stdout='seat0\n')
            if 'show-seat' in args:
                return SimpleNamespace(stdout='session-current\n')
            return SimpleNamespace(stdout='DISPLAY=:0\nWAYLAND_DISPLAY=wayland-0\nAPI_TOKEN=not-for-baseline\nXDG_ACTIVATION_TOKEN=not-for-baseline\n')
        with patch.object(Path, 'read_text', return_value='tty7\n'), patch.object(session, 'run', side_effect=output) as run, \
             patch.object(common.os, 'geteuid', return_value=1001):
            baseline = session.desktop_baseline(BACKGROUND_CONFIG)
        self.assertEqual(baseline['tty'], 'tty7')
        self.assertEqual(baseline['seats'], {'seat0': 'session-current'})
        self.assertEqual(baseline['manager'], {'DISPLAY': ':0', 'WAYLAND_DISPLAY': 'wayland-0'})
        self.assertTrue(all('activate' not in call.args[0] for call in run.call_args_list))

    def test_baseline_change_fails_without_restoration(self):
        baseline = {'tty': 'tty7', 'seats': {'seat0': 'a'}, 'manager': {'DISPLAY': ':0'}}
        for key, changed in [('tty', 'tty8'), ('seats', {'seat0': 'b'}), ('manager', {'DISPLAY': ':99'}), ('tty', None)]:
            with self.subTest(key=key), patch.object(session, 'desktop_baseline', return_value={**baseline, key: changed}), \
                 patch.object(session, 'run') as run, patch.object(session, 'restore_manager') as restore:
                with self.assertRaisesRegex(RuntimeError, 'Cause unknown'):
                    session.check_baseline(BACKGROUND_CONFIG, baseline)
                run.assert_not_called()
                restore.assert_not_called()
        with patch.object(session, 'desktop_baseline', return_value=baseline):
            session.check_baseline(BACKGROUND_CONFIG, {**baseline, 'tty': None})

    def test_cleanup_uses_only_owned_children(self):
        running = MagicMock()
        running.poll.return_value = None
        exited = MagicMock()
        exited.poll.return_value = 0
        with patch.object(session, 'run', side_effect=AssertionError('No global process commands')):
            session.stop_children([('xvfb', running), ('web', exited)])
        running.terminate.assert_called_once()
        exited.terminate.assert_not_called()
        running.wait.assert_called_once()


class BackgroundControlTests(unittest.TestCase):
    def test_internal_seat_entrypoints_are_forbidden(self):
        for function in (control.activate, control.restore_seat):
            with patch.object(control, 'run') as run, patch.object(control, 'active_seat') as seat:
                with self.assertRaisesRegex(RuntimeError, 'forbidden'):
                    function(BACKGROUND_CONFIG)
                run.assert_not_called()
                seat.assert_not_called()
        for action in ('_activate', '_restore-seat'):
            with patch.object(sys, 'argv', ['control.py', action]), patch.object(control, 'load_config', return_value=BACKGROUND_CONFIG), \
                 patch.object(control, 'run') as run:
                with self.assertRaises(RuntimeError):
                    control.main()
                run.assert_not_called()

    def test_user_service_routing_and_owner_check(self):
        with patch.object(common.os, 'geteuid', return_value=1001):
            command = common.service_command(BACKGROUND_CONFIG, 'stop', common.BACKGROUND_UNIT)
        self.assertIn('--user', command)
        self.assertEqual(command[-2:], ['stop', common.BACKGROUND_UNIT])
        self.assertNotIn(common.UNIT, command)
        with patch.object(common.os, 'geteuid', return_value=0):
            command = common.service_command(BACKGROUND_CONFIG, 'start', common.BACKGROUND_UNIT)
        self.assertEqual(command[:4], ['/usr/sbin/runuser', '-u', 'tester', '--'])
        with patch.object(common.os, 'geteuid', return_value=2000), self.assertRaises(RuntimeError):
            common.service_command(BACKGROUND_CONFIG, 'stop', common.BACKGROUND_UNIT)

    def test_stop_and_enable_only_address_background_service(self):
        for action in ('stop', 'enable', 'disable'):
            with patch.object(sys, 'argv', ['control.py', action]), patch.object(control, 'load_config', return_value=BACKGROUND_CONFIG), \
                 patch.object(common.os, 'geteuid', return_value=1001), patch.object(control, 'check_user_manager'), \
                 patch.object(control, 'run') as run, redirect_stdout(io.StringIO()):
                control.main()
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[0][-2:], [action, common.BACKGROUND_UNIT])
                self.assertIn('--user', run.call_args.args[0])

    def test_start_failure_never_falls_back(self):
        with ExitStack() as stack:
            stack.enter_context(patch.object(sys, 'argv', ['control.py', 'start']))
            stack.enter_context(patch.object(control, 'load_config', return_value=BACKGROUND_CONFIG))
            stack.enter_context(patch.object(common.os, 'geteuid', return_value=1001))
            for name in ('check_user_manager', 'check_host', 'no_desktop_conflict', 'no_other_mode', 'free_resources'):
                stack.enter_context(patch.object(control, name))
            run = stack.enter_context(patch.object(control, 'run', side_effect=[SimpleNamespace(returncode=3),
                   subprocess.CalledProcessError(1, ['systemctl', '--user', 'start'])]))
            with self.assertRaises(subprocess.CalledProcessError):
                control.main()
            self.assertEqual(run.call_count, 2)
            self.assertTrue(all(common.BACKGROUND_UNIT in call.args[0] and '--user' in call.args[0] for call in run.call_args_list))

    def test_background_uninstall_removes_only_its_files_and_unit(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            root = Path(temp)
            scripts = root/'scripts'
            scripts.mkdir()
            for name in ('common.py', 'session.py', 'control.py'):
                (scripts/name).write_text('toolkit')
            config_path = root/'config'/'config.json'
            config_path.parent.mkdir()
            config_path.write_text('{}')
            unit = root/common.BACKGROUND_UNIT
            unit.write_text('ExecStart=/usr/bin/python3 /opt/uu-headless-login/session.py --background-launch\n')
            other_unit = root/common.UNIT
            other_unit.write_text('do not touch')
            private = root/'vnc-password.txt'
            private.write_text('do not touch')
            launcher = root/'uu-headless'
            launcher.symlink_to(scripts/'control.py')
            stack.enter_context(patch.object(control, 'LAUNCHER', launcher))
            stack.enter_context(patch.object(control, 'INSTALL_DIR', scripts))
            stack.enter_context(patch.object(control, 'CONFIG', config_path))
            stack.enter_context(patch.object(control, 'unit_path', return_value=unit))
            stack.enter_context(patch.object(control, 'safe_read', return_value=unit.read_text()))
            stack.enter_context(patch.object(control, 'require_root'))
            stack.enter_context(patch.object(control, 'require_manager'))
            stack.enter_context(patch.object(common.os, 'geteuid', return_value=1001))
            run = stack.enter_context(patch.object(control, 'run'))
            stack.enter_context(redirect_stdout(io.StringIO()))
            control.uninstall(BACKGROUND_CONFIG)
            self.assertFalse(unit.exists())
            self.assertFalse(config_path.exists())
            self.assertFalse(scripts.exists())
            self.assertTrue(other_unit.exists())
            self.assertTrue(private.exists())
            self.assertEqual([call.args[0][-2:] for call in run.call_args_list[:2]],
                             [['stop', common.BACKGROUND_UNIT], ['disable', common.BACKGROUND_UNIT]])
            self.assertEqual(run.call_args_list[-1].args[0][-2:], ['--user', 'daemon-reload'])


if __name__ == '__main__':
    unittest.main()
