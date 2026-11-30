#!/usr/bin/env python3
"""Run only the owner's virtual GUI, with loopback-only VNC and web access."""
import argparse
import ctypes
import ctypes.util
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import stat
import string
import subprocess
import time

from common import ENV_KEYS, load_config, no_desktop_conflict, private_directory, run
from common import safe_read, user_directory, user_environment, write_private
from common import HOST_SESSION_KEYS, child_environment, is_background, no_other_mode, user_command


def notify(message):
    address = os.environ.get('NOTIFY_SOCKET')
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect('\0' + address[1:] if address.startswith('@') else address)
            sock.sendall(message.encode())


def manager_values():
    import shlex
    result = {}
    for line in run(['/usr/bin/systemctl', '--user', 'show-environment']).stdout.splitlines():
        key, separator, raw = line.partition('=')
        if separator and key in ENV_KEYS:
            if raw.startswith("$'"):
                raise RuntimeError('Unsupported existing desktop environment quoting; refusing to overwrite')
            values = shlex.split(raw)
            if len(values) > 1:
                raise RuntimeError('Ambiguous desktop environment')
            result[key] = values[0] if values else ''
    return result


def restore_manager(before, published):
    now = manager_values()
    restore, remove = [], []
    for key, expected in published.items():
        if now.get(key) != expected:
            continue
        if key in before:
            restore.append(key + '=' + before[key])
        else:
            remove.append(key)
    if restore:
        run(['/usr/bin/systemctl', '--user', 'set-environment', *restore])
    if remove:
        run(['/usr/bin/systemctl', '--user', 'unset-environment', *remove])


def desktop_baseline(config):
    snapshot = {}
    try:
        snapshot['tty'] = Path('/sys/class/tty/tty0/active').read_text().strip()
    except OSError:
        snapshot['tty'] = None
    try:
        result = run(['/usr/bin/loginctl', 'list-seats', '--no-legend'])
        seats = {}
        for line in result.stdout.splitlines():
            name = line.split()[0]
            if not name.isascii() or not all(char.isalnum() or char in '_-' for char in name):
                raise RuntimeError('Unrecognized seat identifier')
            seats[name] = run(['/usr/bin/loginctl', 'show-seat', name, '--property=ActiveSession', '--value']).stdout.strip()
        snapshot['seats'] = seats
    except (OSError, subprocess.SubprocessError):
        snapshot['seats'] = None
    # Read the actual user manager, not the private D-Bus session used by the GUI.
    output = run(user_command(config, ['/usr/bin/systemctl', '--user', 'show-environment'])).stdout
    watched = set(ENV_KEYS) | {'WAYLAND_DISPLAY', 'XDG_VTNR', 'XDG_SESSION_CLASS',
                               'DESKTOP_SESSION', 'GDMSESSION', 'DBUS_SESSION_BUS_ADDRESS', 'XDG_RUNTIME_DIR'}
    snapshot['manager'] = dict(line.split('=', 1) for line in output.splitlines()
                               if '=' in line and line.split('=', 1)[0] in watched)
    return snapshot


def check_baseline(config, baseline):
    current = desktop_baseline(config)
    changed = [key for key, value in baseline.items() if value is not None and current.get(key) != value]
    if changed:
        raise RuntimeError('Host desktop baseline changed ('+', '.join(changed)+
                           '); stopping only this toolkit. Cause unknown; no seat or environment restoration attempted')


def private_bus_launch(config):
    if not is_background(config) or os.getuid() != config['uid'] or os.getuid() == 0:
        raise RuntimeError('Background launcher must run as the configured non-root user')
    no_desktop_conflict(config)
    no_other_mode(config)
    environment = dict(os.environ)
    for key in (*HOST_SESSION_KEYS, 'DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS',
                'XDG_CURRENT_DESKTOP', 'XDG_SESSION_DESKTOP'):
        environment.pop(key, None)
    environment.update(HOME=config['home'], XDG_RUNTIME_DIR='/run/user/'+str(config['uid']),
                       UU_BACKGROUND_SESSION='1')
    os.execve('/usr/bin/dbus-run-session', ['/usr/bin/dbus-run-session', '--', '/usr/bin/python3',
              str(Path(__file__).resolve()), '--background-child'], environment)


def publish_manager(config, base, session_id):
    if is_background(config):
        return None, {}
    before = manager_values()
    published = user_environment(config, session_id)
    write_private(base/'manager-before.json', json.dumps({'before': before, 'published': published}))
    try:
        run(['/usr/bin/systemctl', '--user', 'set-environment', *[key+'='+value for key, value in published.items()]])
    except Exception:
        try:
            restore_manager(before, published)
        except Exception:
            print('User-manager recovery failed; inspect the private manager-before.json before manual recovery.', flush=True)
        raise
    return before, published


def stop_children(children):
    for _, process in reversed(children):
        if process.poll() is None:
            process.terminate()
    deadline = time.monotonic() + 10
    for _, process in reversed(children):
        try:
            process.wait(timeout=max(0, deadline-time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def verify_loopback(port, process):
    # -no6 alone does not prevent LibVNCServer from creating an IPv6 listener.
    output = run(['/usr/bin/ss', '-H', '-lnt', 'sport = :' + str(port)]).stdout
    addresses = [line.split()[3] for line in output.splitlines() if len(line.split()) >= 5]
    if process.poll() is not None or not addresses or any(value != '127.0.0.1:' + str(port) for value in addresses):
        raise RuntimeError('Refusing non-loopback or missing listener on port ' + str(port))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--background-launch', action='store_true')
    mode.add_argument('--background-child', action='store_true')
    args = parser.parse_args()
    config = load_config()
    if os.getuid() != config['uid'] or os.getuid() == 0:
        raise RuntimeError('Run only through the configured non-root systemd service')
    if args.background_launch:
        private_bus_launch(config)
        return
    background = is_background(config)
    if background != args.background_child:
        raise RuntimeError('Service entrypoint does not match the configured mode; no fallback allowed')
    if background and (os.environ.get('UU_BACKGROUND_SESSION') != '1'
                       or not os.environ.get('DBUS_SESSION_BUS_ADDRESS')
                       or os.environ['DBUS_SESSION_BUS_ADDRESS'] == 'unix:path=/run/user/%d/bus' % config['uid']):
        raise RuntimeError('Background session was not launched with a private D-Bus bus')
    session_id = None if background else os.environ.get('XDG_SESSION_ID')
    if not background and not session_id:
        raise RuntimeError('PAM did not register an X11 session; check journalctl -u uu-headless-login')
    no_desktop_conflict(config, session_id)
    no_other_mode(config)
    from common import free_resources
    free_resources(config)
    baseline = desktop_baseline(config) if background else None
    os.umask(0o077)
    base = user_directory(config)
    private_directory(base, os.getuid())
    if baseline is not None:
        write_private(base/'desktop-baseline.json', json.dumps(baseline))
        unavailable = [key for key, value in baseline.items() if value is None]
        if unavailable:
            print('Read-only desktop monitoring unavailable for: '+', '.join(unavailable), flush=True)
    lock_fd = os.open(base/'session.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    environment = child_environment(config, os.environ, session_id)
    if not background:
        os.environ.update(user_environment(config, session_id))
        os.environ.update(XDG_RUNTIME_DIR=environment['XDG_RUNTIME_DIR'],
                          DBUS_SESSION_BUS_ADDRESS=environment['DBUS_SESSION_BUS_ADDRESS'])
    children = []
    stopped = [False]
    before, published = None, {}

    def stop(_signum, _frame):
        stopped[0] = True

    def start(name, arguments):
        if stopped[0]:
            raise RuntimeError('Session stop requested during startup')
        target = base/(name + '.log')
        if target.exists():
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise RuntimeError('Unsafe private log file')
            rotated = base/(name + '.previous.log')
            if rotated.is_symlink():
                raise RuntimeError('Unsafe log rotation path')
            target.replace(rotated)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'ab', buffering=0) as log:
            process = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                       env=environment)
        children.append((name, process))
        return process

    def wait_port(port, process):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not stopped[0]:
            if process.poll() is not None:
                raise RuntimeError('Child process exited during startup')
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.2):
                    verify_loopback(port, process)
                    return
            except (ConnectionError, socket.timeout):
                time.sleep(.1)
        raise RuntimeError('Local login port did not become ready')

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        for item in ('Xauthority', 'vnc.passwd', 'vnc-password.txt'):
            if os.path.lexists(base/item):
                safe_read(base/item, owner=os.getuid(), private=True, binary=True)
                if (base/item).is_symlink():
                    raise RuntimeError('Refusing symbolic link in login state')
        auth = base/'Xauthority'
        # A fresh Xauthority cookie belongs only to this virtual X server.
        write_private(auth, '')
        run(['/usr/bin/xauth', '-f', str(auth)], input='add :%d MIT-MAGIC-COOKIE-1 %s\n' %
            (config['display'], secrets.token_hex(16)))
        xvfb = start('xvfb', ['/usr/bin/Xvfb', ':'+str(config['display']), '-screen', '0', '1280x800x24',
                             '-nolisten', 'tcp', '-auth', str(auth), '-noreset'])
        x11 = ctypes.CDLL(ctypes.util.find_library('X11'))
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        deadline = time.monotonic()+15
        while time.monotonic() < deadline and not stopped[0]:
            if xvfb.poll() is not None:
                raise RuntimeError('Xvfb exited; check its private log')
            # Xlib reads XAUTHORITY from this process; scope it to this readiness check.
            original_auth = os.environ.get('XAUTHORITY')
            try:
                os.environ['XAUTHORITY'] = environment['XAUTHORITY']
                display = x11.XOpenDisplay(environment['DISPLAY'].encode())
            finally:
                if original_auth is None:
                    os.environ.pop('XAUTHORITY', None)
                else:
                    os.environ['XAUTHORITY'] = original_auth
            if display:
                x11.XCloseDisplay(display)
                break
            time.sleep(.1)
        else:
            raise RuntimeError('X11 display unavailable')
        start('openbox', ['/usr/bin/openbox', '--sm-disable'])
        password_path = base/'vnc-password.txt'
        if password_path.exists():
            password = safe_read(password_path, owner=os.getuid(), private=True).strip()
        else:
            password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))
            write_private(password_path, password+'\n', exclusive=True)
        if len(password) != 8 or not password.isascii() or not password.isalnum():
            raise RuntimeError('Invalid private VNC password file')
        vnc_auth = base/'vnc.passwd'
        if vnc_auth.exists():
            info = vnc_auth.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise RuntimeError('Unsafe VNC authentication file')
        library = ctypes.CDLL(ctypes.util.find_library('vncserver'))
        store = library.rfbEncryptAndStorePasswd
        store.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        store.restype = ctypes.c_int
        if store(password.encode(), os.fsencode(vnc_auth)) != 0:
            raise RuntimeError('Failed to create private VNC authentication')
        vnc_auth.chmod(0o600)
        vnc = start('vnc', ['/usr/bin/x11vnc', '-display', environment['DISPLAY'], '-auth', str(auth),
            '-listen', '127.0.0.1', '-rfbport', str(config['vnc_port']), '-noipv6', '-rfbportv6', '-1',
            '-rfbauth', str(vnc_auth), '-forever', '-shared', '-noxdamage', '-noxrecord', '-nosel', '-noremote'])
        wait_port(config['vnc_port'], vnc)
        web = start('web', ['/usr/bin/websockify', '--web', '/usr/share/novnc',
            '127.0.0.1:'+str(config['web_port']), '127.0.0.1:'+str(config['vnc_port'])])
        wait_port(config['web_port'], web)
        if baseline is not None:
            check_baseline(config, baseline)
        no_desktop_conflict(config, session_id)
        before, published = publish_manager(config, base, session_id)
        start('uuyc', ['/usr/bin/uuyc'])
        if baseline is not None:
            check_baseline(config, baseline)
        message = ('Experimental background display ready; UU login and port mapping unverified' if background
                   else 'Virtual display ready; activating approved logind session')
        notify('READY=1\nSTATUS='+message)
        print('UU virtual GUI ready; web/VNC listen on loopback only. Login must be completed by the user.', flush=True)
        while not stopped[0]:
            if baseline is not None:
                check_baseline(config, baseline)
            for name, process in children:
                if process.poll() is not None:
                    raise RuntimeError(name + ' exited; refusing an unattended restart loop')
            time.sleep(1)
    finally:
        stop_children(children)
        if not background and before is not None:
            try:
                restore_manager(before, published)
            except Exception:
                print('Could not restore user-manager display environment; inspect manager-before.json before manual cleanup.', flush=True)
        os.close(lock_fd)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('Virtual session failed: ' + str(error), flush=True)
        raise SystemExit(1)
