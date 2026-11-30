"""Shared configuration and preflight checks for the virtual UU session."""
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess

VERSION = '1.0.1'
UNIT = 'uu-headless-login.service'
BACKGROUND_UNIT = 'uu-headless-login-background.service'
HOST_SESSION_KEYS = ('WAYLAND_DISPLAY', 'XDG_SESSION_ID', 'XDG_SEAT', 'XDG_VTNR',
                     'XDG_SESSION_TYPE', 'XDG_SESSION_CLASS', 'SESSION_MANAGER',
                     'DESKTOP_SESSION', 'GDMSESSION', 'DBUS_STARTER_ADDRESS',
                     'DBUS_STARTER_BUS_TYPE', 'DBUS_SESSION_BUS_PID', 'DBUS_SESSION_BUS_WINDOWID',
                     'XDG_SESSION_COOKIE', 'XDG_ACTIVATION_TOKEN', 'DESKTOP_STARTUP_ID', 'WINDOWID')
INSTALL_DIR = Path('/opt/uu-headless-login')
LAUNCHER = Path('/usr/local/bin/uu-headless')
CONFIG = Path('/etc/uu-headless-login/config.json')
SAVED_SEAT = Path('/run/uu-headless-login-control/seat.json')
ENV_KEYS = ('DISPLAY', 'XAUTHORITY', 'XDG_CURRENT_DESKTOP', 'XDG_SESSION_DESKTOP',
            'XDG_SESSION_TYPE', 'XDG_SESSION_ID', 'XDG_SEAT')


def run(args, timeout=15, check=True, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          check=check, **kwargs)


def properties(args):
    return dict(line.split('=', 1) for line in run(args).stdout.splitlines() if '=' in line)


def safe_read(path, owner=None, private=False, limit=65536, binary=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise RuntimeError('Not a bounded regular file: ' + str(path))
        if owner is not None and info.st_uid != owner:
            raise RuntimeError('Unexpected file owner: ' + str(path))
        if info.st_mode & (0o077 if private else 0o022):
            raise RuntimeError('Unsafe file permissions: ' + str(path))
        data = os.read(fd, limit + 1)
        if len(data) > limit:
            raise RuntimeError('File exceeded size limit')
        return data if binary else data.decode('utf-8')
    finally:
        os.close(fd)


def private_directory(path, owner):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or info.st_mode & 0o077:
        raise RuntimeError('Expected an owner-only directory: ' + str(path))


def write_private(path, text, exclusive=False):
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    if exclusive:
        flags |= os.O_EXCL
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            raise RuntimeError('Unsafe output file: ' + str(path))
        os.fchmod(fd, 0o600)
        os.ftruncate(fd, 0)
        with os.fdopen(fd, 'w', closefd=False) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(fd)
    finally:
        os.close(fd)


def is_background(config):
    return config.get('mode', 'seat') == 'background'


def unit_name(config):
    return BACKGROUND_UNIT if is_background(config) else UNIT


def unit_path(config):
    return Path('/etc/systemd/user' if is_background(config) else '/etc/systemd/system')/unit_name(config)


def user_command(config, args):
    if os.geteuid() not in (0, config['uid']):
        raise RuntimeError('Only the configured desktop owner or root may manage this session')
    command = ['/usr/bin/env', '-u', 'DBUS_STARTER_ADDRESS', '-u', 'DBUS_STARTER_BUS_TYPE',
               'HOME='+config['home'], 'XDG_RUNTIME_DIR=/run/user/'+str(config['uid']),
               'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/%d/bus' % config['uid'], *args]
    if os.geteuid() == config['uid']:
        return command
    return ['/usr/sbin/runuser', '-u', config['user'], '--', *command]


def service_command(config, *args):
    if is_background(config):
        return user_command(config, ['/usr/bin/systemctl', '--user', *args])
    return ['/usr/bin/systemctl', *args]


def check_user_manager(config):
    result = run(user_command(config, ['/usr/bin/systemctl', '--user', 'show-environment']), check=False)
    if result.returncode:
        raise RuntimeError('User manager unavailable. Log in as the selected user; linger is not enabled automatically')


def make_config(user, display=99, vt=None, vnc_port=15900, web_port=16080, mode='seat'):
    account = pwd.getpwnam(user)
    if mode == 'background' and vt is not None:
        raise ValueError('--vt is not allowed in background mode')
    value = {'version': 1, 'mode': mode, 'user': user, 'uid': account.pw_uid, 'home': account.pw_dir,
             'display': display, 'vt': (2 if vt is None else vt) if mode == 'seat' else None,
             'vnc_port': vnc_port, 'web_port': web_port}
    validate(value)
    return value


def validate(config):
    if config.get('version') != 1 or not re.fullmatch(r'[a-z_][a-z0-9_-]*\$?', config.get('user', '')):
        raise ValueError('Invalid configuration version or username')
    account = pwd.getpwnam(config['user'])
    if account.pw_uid == 0 or config.get('uid') != account.pw_uid or config.get('home') != account.pw_dir:
        raise ValueError('A real non-root user with a matching home is required')
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', account.pw_dir) or '..' in Path(account.pw_dir).parts:
        raise ValueError('Home paths containing whitespace or special characters are not supported')
    if not Path(account.pw_dir).is_dir():
        raise ValueError('User home does not exist')
    if config.get('mode', 'seat') not in ('seat', 'background'):
        raise ValueError('Unknown session mode')
    if is_background(config) and config.get('vt') is not None:
        raise ValueError('Background mode must not specify a virtual terminal')
    ranges = [('display', 1, 199), ('vnc_port', 1024, 65535), ('web_port', 1024, 65535)]
    if not is_background(config):
        ranges.append(('vt', 2, 12))
    for key, low, high in ranges:
        if type(config.get(key)) is not int or not low <= config[key] <= high:
            raise ValueError('Invalid ' + key)
    if config['vnc_port'] == config['web_port']:
        raise ValueError('VNC and web ports must differ')
    return config


def load_config():
    return validate(json.loads(safe_read(CONFIG, owner=0)))


def user_directory(config):
    name = 'uu-headless-login-background' if is_background(config) else 'uu-headless-login'
    return Path(config['home']) / '.local/share' / name


def user_environment(config, session=None):
    root = user_directory(config)
    result = {'DISPLAY': ':' + str(config['display']), 'XAUTHORITY': str(root / 'Xauthority'),
              'XDG_CURRENT_DESKTOP': 'Openbox', 'XDG_SESSION_DESKTOP': 'openbox'}
    if not is_background(config):
        result.update(XDG_SESSION_TYPE='x11', XDG_SEAT='seat0')
        if session:
            result['XDG_SESSION_ID'] = session
    return result


def child_environment(config, source, session=None):
    result = dict(source)
    if is_background(config):
        for key in HOST_SESSION_KEYS:
            result.pop(key, None)
        # A private session bus is supplied by dbus-run-session, never the desktop bus.
        if not result.get('DBUS_SESSION_BUS_ADDRESS'):
            raise RuntimeError('Background mode requires its private D-Bus session')
    else:
        result['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=/run/user/%d/bus' % config['uid']
    result.update(user_environment(config, session))
    result.update(HOME=config['home'], QT_QPA_PLATFORM='xcb', QT_QPA_PLATFORMTHEME='',
                  XDG_RUNTIME_DIR='/run/user/'+str(config['uid']))
    for key in ('NOTIFY_SOCKET', 'LISTEN_FDS', 'LISTEN_PID', 'UU_BACKGROUND_SESSION'):
        result.pop(key, None)
    return result


def sessions():
    output = run(['/usr/bin/loginctl', 'list-sessions', '--no-legend']).stdout
    result = []
    for row in output.splitlines():
        session_id = row.split()[0]
        if not re.fullmatch(r'[A-Za-z0-9_-]+', session_id):
            raise RuntimeError('Could not parse logind session list safely')
        try:
            value = properties(['/usr/bin/loginctl', 'show-session', session_id,
                '--property=Id', '--property=User', '--property=Active', '--property=Remote',
                '--property=Type', '--property=Class', '--property=State', '--property=Seat',
                '--property=VTNr', '--property=Leader'])
            result.append(value)
        except subprocess.CalledProcessError as error:
            raise RuntimeError('Session changed or could not be inspected; retry preflight') from error
    return result


def no_desktop_conflict(config, own_session=None):
    for session in ([] if is_background(config) else sessions()):
        if session.get('Id') == own_session or session.get('State') == 'closing':
            continue
        if session.get('Type') in ('x11', 'wayland') and session.get('Class') in ('user', 'greeter'):
            raise RuntimeError('Existing graphical session found; refusing to switch desktop')
        if session.get('Seat') == 'seat0' and session.get('VTNr') == str(config['vt']):
            raise RuntimeError('Chosen virtual terminal is already in use')
    result = run(['/usr/bin/pgrep', '-x', 'uuyc'], check=False)
    if result.returncode == 0:
        raise RuntimeError('Official UU GUI already running; leave it untouched or stop it manually before starting this toolkit')
    if result.returncode != 1:
        raise RuntimeError('Could not check existing UU process')
    if is_background(config):
        result = run(user_command(config, ['/usr/bin/systemctl', '--user', 'show', 'uuyc-gui.service',
                                          '--property=ActiveState', '--value']), check=False)
        if result.returncode or result.stdout.strip() not in ('inactive', 'failed'):
            raise RuntimeError('Official GUI user service is active or cannot be inspected; refusing a competing instance')


def no_other_mode(config):
    commands = [['/usr/bin/systemctl', 'show', 'uu-login-desktop.service', '--property=ActiveState', '--value']]
    if is_background(config):
        commands.append(['/usr/bin/systemctl', 'show', UNIT, '--property=ActiveState', '--value'])
    elif (Path('/etc/systemd/user')/BACKGROUND_UNIT).exists():
        commands.append(user_command(config, ['/usr/bin/systemctl', '--user', 'show', BACKGROUND_UNIT,
                                              '--property=ActiveState', '--value']))
    for command in commands:
        result = run(command, check=False)
        if result.returncode or result.stdout.strip() not in ('inactive', 'failed'):
            raise RuntimeError('Another toolkit session is active or cannot be inspected; no session was stopped')


def check_host(config=None):
    release = {}
    for line in Path('/etc/os-release').read_text().splitlines():
        if '=' in line:
            key, value = line.split('=', 1)
            release[key] = value.strip('"')
    if release.get('ID') != 'ubuntu' or release.get('VERSION_ID') not in ('22.04', '24.04'):
        raise RuntimeError('This toolkit targets Ubuntu 22.04/24.04 only; only 24.04 has been live-validated')
    if run(['/usr/bin/dpkg', '--print-architecture']).stdout.strip() != 'amd64':
        raise RuntimeError('The current official Linux package is amd64-only')
    if not Path('/run/systemd/system').is_dir():
        raise RuntimeError('A full systemd/logind host is required; ordinary containers are not supported')
    if not is_background(config or {}):
        seat = properties(['/usr/bin/loginctl', 'show-seat', 'seat0', '--property=CanTTY'])
        if seat.get('CanTTY') != 'yes':
            raise RuntimeError('seat0 virtual terminals are unavailable')
    return release['VERSION_ID']


def free_resources(config):
    if not is_background(config) and not Path('/dev/tty' + str(config['vt'])).exists():
        raise RuntimeError('Chosen virtual terminal does not exist')
    for path in ['/tmp/.X%d-lock' % config['display'], '/tmp/.X11-unix/X%d' % config['display']]:
        if os.path.lexists(path):
            raise RuntimeError('Display is reserved; choose a different --display (stale locks are never deleted automatically)')
    for port in (config['vnc_port'], config['web_port']):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', port))


def unit_text(config):
    validate(config)
    if is_background(config):
        return '''[Unit]
Description=Experimental background Xvfb login for the official UU client
ConditionUser={user}
StartLimitIntervalSec=120
StartLimitBurst=2

[Service]
Type=notify
NotifyAccess=all
Environment=HOME={home}
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/usr/bin/python3 /opt/uu-headless-login/session.py --background-launch
StandardInput=null
StandardOutput=journal
StandardError=journal
TimeoutStartSec=90
TimeoutStopSec=20
Restart=no
KillMode=control-group
UMask=0077

[Install]
WantedBy=default.target
'''.format(**config)
    return '''[Unit]
Description=Virtual X11 login session for the official UU client
After=network-online.target systemd-user-sessions.service
Wants=network-online.target
StartLimitIntervalSec=120
StartLimitBurst=2

[Service]
Type=notify
NotifyAccess=main
User={user}
PAMName=login
TTYPath=/dev/tty{vt}
StandardInput=tty
StandardOutput=journal
StandardError=journal
TTYReset=yes
Environment=HOME={home}
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=XDG_SESSION_TYPE=x11
Environment=XDG_SESSION_CLASS=user
Environment=XDG_SEAT=seat0
Environment=XDG_VTNR={vt}
Environment=DISPLAY=:{display}
Environment=XAUTHORITY={home}/.local/share/uu-headless-login/Xauthority
ExecStart=/usr/bin/python3 /opt/uu-headless-login/session.py
ExecStartPost=+/usr/bin/python3 /opt/uu-headless-login/control.py _activate
ExecStopPost=+/usr/bin/python3 /opt/uu-headless-login/control.py _restore-seat
TimeoutStartSec=90
TimeoutStopSec=20
Restart=no
KillMode=control-group
UMask=0077

[Install]
WantedBy=multi-user.target
'''.format(**config)
