#!/usr/bin/env python3
"""Manage only this toolkit's session; never delete official UU account data."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True

from common import CONFIG, INSTALL_DIR, LAUNCHER, SAVED_SEAT, UNIT, check_host, free_resources, load_config
from common import no_desktop_conflict, private_directory, properties, run, safe_read, sessions
from common import user_directory, write_private
from common import is_background, user_command, service_command, unit_name, unit_path, no_other_mode, check_user_manager


def require_root():
    if os.geteuid() != 0:
        raise RuntimeError('Use sudo for this operation; never send passwords to an assistant or log')


def active_seat():
    return properties(['/usr/bin/loginctl', 'show-seat', 'seat0', '--property=ActiveSession']).get('ActiveSession', '')


def require_seat_mode(config):
    if is_background(config):
        raise RuntimeError('Seat activation and restoration are forbidden in background mode')


def require_manager(config):
    if is_background(config):
        if os.geteuid() not in (0, config['uid']):
            raise RuntimeError('Only the configured desktop owner or root may manage this session')
        check_user_manager(config)
    else:
        require_root()


def activate(config):
    require_seat_mode(config)
    require_root()
    main_pid = run(['/usr/bin/systemctl', 'show', UNIT, '--property=MainPID', '--value']).stdout.strip()
    matches = [item for item in sessions() if item.get('User') == str(config['uid'])
               and item.get('VTNr') == str(config['vt']) and item.get('Seat') == 'seat0'
               and item.get('Type') == 'x11' and item.get('Remote') == 'no'
               and item.get('Leader') == main_pid and item.get('Class') == 'user']
    if len(matches) != 1:
        raise RuntimeError('The service has no matching real PAM/logind X11 session; refusing activation')
    session_id = matches[0]['Id']
    previous = active_seat()
    if previous and previous != session_id:
        previous_info = next((item for item in sessions() if item.get('Id') == previous), {})
        if previous_info.get('Type') in ('x11', 'wayland'):
            raise RuntimeError('Another graphical desktop is active; refusing to take its seat')
    private_directory(SAVED_SEAT.parent, 0)
    write_private(SAVED_SEAT, json.dumps({'previous': previous, 'ours': session_id})+'\n')
    run(['/usr/bin/loginctl', 'activate', session_id])
    info = properties(['/usr/bin/loginctl', 'show-session', session_id, '--property=Active'])
    if info.get('Active') != 'yes':
        raise RuntimeError('logind did not activate the virtual X11 session')
    print('Virtual X11 session active. Open the SSH-forwarded login page; this does not imply UU login succeeded.')


def restore_seat(config):
    require_seat_mode(config)
    require_root()
    if not SAVED_SEAT.exists():
        return
    saved = json.loads(safe_read(SAVED_SEAT, owner=0, private=True))
    previous = saved.get('previous')
    current = active_seat()
    if previous and previous != saved.get('ours') and current in ('', saved.get('ours')):
        valid = {item.get('Id') for item in sessions()}
        if previous in valid:
            run(['/usr/bin/loginctl', 'activate', previous])
    SAVED_SEAT.unlink()


def status(config):
    print('Mode: '+config.get('mode', 'seat'))
    print('Service state describes the virtual display only; port mapping has not been verified.')
    if is_background(config):
        print('Official CLI status is user-scoped and may not identify this private-bus GUI; confirm login in noVNC.')
    print(run(service_command(config, 'show', unit_name(config), '--property=ActiveState', '--property=SubState',
               '--property=UnitFileState', '--property=MainPID'), check=False).stdout.strip())
    result = run(user_command(config, ['/usr/bin/uuyc-cli', 'status', '--json']), timeout=20, check=False)
    for text in (result.stdout, result.stderr):
        try:
            value = json.loads(text)
            data = value.get('data') or {}
            print(json.dumps({'officialStatus': {key: data.get(key) for key in
                ('appVersion', 'isLoggedIn', 'serviceStatus', 'networkStatus', 'lastError')},
                'success': value.get('success'), 'errorCode': (value.get('error') or {}).get('code')}, ensure_ascii=False))
            return
        except (ValueError, AttributeError):
            continue
    print('Official CLI returned no JSON; inspect status manually. No raw account data is displayed.')


def uninstall(config):
    require_root()
    unit = unit_path(config)
    if unit.is_symlink():
        raise RuntimeError('Unexpected symlink service file; refusing removal')
    text = safe_read(unit, owner=0)
    expected = 'ExecStart=/usr/bin/python3 /opt/uu-headless-login/session.py'
    if is_background(config):
        expected += ' --background-launch'
    if expected not in text.splitlines():
        raise RuntimeError('Unit does not belong to this toolkit mode')
    require_manager(config)
    run(service_command(config, 'stop', unit_name(config)), timeout=35)
    run(service_command(config, 'disable', unit_name(config)))
    unit.unlink()
    # Remove only the fixed files installed by this toolkit; never remove UU data or packages.
    for name in ('common.py', 'session.py', 'control.py'):
        file = INSTALL_DIR/name
        if file.exists() or file.is_symlink():
            file.unlink()
    try:
        INSTALL_DIR.rmdir()
    except OSError:
        pass
    CONFIG.unlink()
    try:
        CONFIG.parent.rmdir()
    except OSError:
        pass
    launcher = LAUNCHER
    if launcher.is_symlink() and os.readlink(launcher) == str(INSTALL_DIR/'control.py'):
        launcher.unlink()
    run(service_command(config, 'daemon-reload'))
    print('Toolkit removed. Official uuyc package, its service, accounts, logs and dependency packages were NOT deleted.')
    print('Toolkit access password and private logs are retained at '+str(user_directory(config)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check', 'start', 'stop', 'status', 'access',
        'enable', 'disable', 'uninstall', '_activate', '_restore-seat'])
    args = parser.parse_args()
    config = load_config()
    if args.action == '_restore-seat':
        restore_seat(config)
        return
    if args.action == 'check':
        check_host(config)
        no_desktop_conflict(config)
        no_other_mode(config)
        free_resources(config)
        if is_background(config):
            check_user_manager(config)
        print('Host preflight passed. No changes made; this does not verify login or remote-control compatibility.')
    elif args.action == 'start':
        require_manager(config)
        if run(service_command(config, 'is-active', '--quiet', unit_name(config)), check=False).returncode == 0:
            print('This toolkit session is already running; it was not restarted.')
            return
        check_host(config)
        no_desktop_conflict(config)
        no_other_mode(config)
        free_resources(config)
        run(service_command(config, 'start', unit_name(config)), timeout=105)
        print('Virtual display started; verify official login separately. Run uu-headless access as its owner or root.')
    elif args.action == 'stop':
        require_manager(config)
        run(service_command(config, 'stop', unit_name(config)), timeout=35)
        print('Virtual GUI stopped without logging out or deleting official UU data. Official supervisor/socket were not disabled.')
    elif args.action == 'status':
        status(config)
    elif args.action == 'access':
        if os.geteuid() not in (0, config['uid']):
            raise RuntimeError('Only the desktop owner or root can view the access password')
        if not sys.stdout.isatty():
            raise RuntimeError('Access password is displayed only in your interactive terminal')
        file = user_directory(config)/'vnc-password.txt'
        password = safe_read(file, owner=config['uid'], private=True).strip()
        print('On YOUR computer, keep this SSH tunnel open (replace SERVER with your host):')
        print('ssh -N -L 127.0.0.1:%d:127.0.0.1:%d %s@SERVER' % (config['web_port'], config['web_port'], config['user']))
        print('Browser: http://127.0.0.1:%d/vnc.html?autoconnect=1&resize=scale' % config['web_port'])
        print('VNC access password (not your UU password): '+password)
        print('Alternatively forward remote port %d in Cursor. Do not expose this port publicly.' % config['web_port'])
    elif args.action in ('enable', 'disable'):
        require_manager(config)
        run(service_command(config, args.action, unit_name(config)))
        print('Startup setting changed; current session not restarted. Linger was not changed; reboot/login persistence is unverified.')
        if is_background(config):
            print('User service startup depends on the user manager. Logout may stop it; this is not guaranteed unattended boot startup.')
    elif args.action == '_activate':
        activate(config)
    elif args.action == 'uninstall':
        uninstall(config)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('Error: '+str(error), file=sys.stderr)
        raise SystemExit(1)
