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
INSTALL_DIR = Path('/opt/uu-headless-login')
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


def make_config(user, display=99, vt=2, vnc_port=15900, web_port=16080):
    account = pwd.getpwnam(user)
    value = {'version': 1, 'user': user, 'uid': account.pw_uid, 'home': account.pw_dir,
             'display': display, 'vt': vt, 'vnc_port': vnc_port, 'web_port': web_port}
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
    for key, low, high in [('display', 1, 199), ('vt', 2, 12), ('vnc_port', 1024, 65535), ('web_port', 1024, 65535)]:
        if type(config.get(key)) is not int or not low <= config[key] <= high:
            raise ValueError('Invalid ' + key)
    if config['vnc_port'] == config['web_port']:
        raise ValueError('VNC and web ports must differ')
    return config


def load_config():
    return validate(json.loads(safe_read(CONFIG, owner=0)))


def user_directory(config):
    return Path(config['home']) / '.local/share/uu-headless-login'


def user_environment(config, session=None):
    root = user_directory(config)
    result = {'DISPLAY': ':' + str(config['display']), 'XAUTHORITY': str(root / 'Xauthority'),
              'XDG_CURRENT_DESKTOP': 'Openbox', 'XDG_SESSION_DESKTOP': 'openbox',
              'XDG_SESSION_TYPE': 'x11', 'XDG_SEAT': 'seat0'}
    if session:
        result['XDG_SESSION_ID'] = session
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
    for session in sessions():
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


def check_host():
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
    seat = properties(['/usr/bin/loginctl', 'show-seat', 'seat0', '--property=CanTTY'])
    if seat.get('CanTTY') != 'yes':
        raise RuntimeError('seat0 virtual terminals are unavailable')
    return release['VERSION_ID']


def free_resources(config):
    if not Path('/dev/tty' + str(config['vt'])).exists():
        raise RuntimeError('Chosen virtual terminal does not exist')
    for path in ['/tmp/.X%d-lock' % config['display'], '/tmp/.X11-unix/X%d' % config['display']]:
        if os.path.lexists(path):
            raise RuntimeError('Display is reserved; choose a different --display (stale locks are never deleted automatically)')
    for port in (config['vnc_port'], config['web_port']):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', port))


def unit_text(config):
    validate(config)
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
