#!/usr/bin/env python3
"""Prepare an official package for review, or install an isolated login toolkit."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

from common import CONFIG, INSTALL_DIR, UNIT, VERSION, check_host, free_resources, make_config
from common import no_desktop_conflict, private_directory, run, unit_text
from common import BACKGROUND_UNIT, is_background, check_user_manager, no_other_mode, service_command, unit_path

ROOT = Path(__file__).resolve().parent
PACKAGES = ['xvfb', 'openbox', 'x11vnc', 'novnc', 'websockify', 'xauth',
            'fonts-wqy-microhei', 'python3', 'dbus-user-session', 'libpam-systemd',
            'iproute2', 'procps', 'util-linux', 'ca-certificates']
OFFICIAL_URL = 'https://api.nrd.nie.163.com/api/v1/release/dl/8?channel=gwqd'
ENV = {**os.environ, 'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'}


def check_deb(package):
    if package.is_symlink() or not package.is_file():
        raise RuntimeError('Package must be a regular local .deb file')
    result = run(['/usr/bin/dpkg-deb', '-f', str(package), 'Package', 'Version', 'Architecture', 'Depends'])
    fields = dict(line.split(': ', 1) for line in result.stdout.splitlines() if ': ' in line)
    if fields.get('Package') != 'uuyc' or fields.get('Architecture') != 'amd64':
        raise RuntimeError('Unexpected package name or architecture')
    if not re.fullmatch(r'\d+\.\d+\.\d+\.\d+-\d+', fields.get('Version', '')):
        raise RuntimeError('Unexpected official package version format')
    digest = hashlib.sha256()
    with package.open('rb') as source:
        for block in iter(lambda: source.read(1024*1024), b''):
            digest.update(block)
    return {'package': fields['Package'], 'version': fields['Version'], 'architecture': fields['Architecture'],
            'depends': fields.get('Depends'), 'sha256': digest.hexdigest(),
            'publisherSignatureVerified': False}


def prepare(directory):
    os.umask(0o077)
    private_directory(directory, os.getuid())
    package = directory/'uuyc.deb'
    if package.exists() or package.is_symlink():
        raise RuntimeError('Review directory already contains a package; use a new --review-dir')
    curl = shutil.which('curl')
    if not curl:
        raise RuntimeError('Install curl from Ubuntu repositories first, then retry')
    run([curl, '--fail', '--show-error', '--location', '--proto', '=https', '--proto-redir', '=https',
         '--connect-timeout', '15', '--max-time', '600', '--output', str(package), OFFICIAL_URL], timeout=620)
    metadata = check_deb(package)
    raw = subprocess.run(['/usr/bin/dpkg-deb', '--ctrl-tarfile', str(package)], check=True,
                         capture_output=True, timeout=30).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for entry in archive.getmembers():
            name = entry.name.removeprefix('./')
            if name in ('control', 'preinst', 'postinst', 'prerm', 'postrm', 'conffiles') and entry.isfile():
                if entry.size > 1024*1024:
                    raise RuntimeError('Unexpectedly large package maintenance script')
                with (directory/(name+'.txt')).open('x') as handle:
                    handle.write(archive.extractfile(entry).read().decode('utf-8', 'replace'))
    with (directory/'package-review.json').open('x') as handle:
        json.dump(metadata, handle, indent=2)
        handle.write('\n')
    print(json.dumps(metadata, indent=2))
    print('Prepared only; nothing installed. Review all maintenance scripts in '+str(directory))
    print('The SHA-256 records this downloaded artifact; it is NOT a publisher signature.')


def account_config(args):
    name = args.user or os.environ.get('SUDO_USER') or os.environ.get('USER')
    if not name or name == 'root':
        raise RuntimeError('Specify --user EXISTING_NON_ROOT_USER')
    return make_config(name, args.display, args.vt, args.vnc_port, args.web_port, args.mode)


def verify_sources():
    hashes = json.loads((ROOT/'SHA256SUMS.json').read_text())
    for name in ('common.py', 'session.py', 'control.py', 'install.py'):
        candidate = ROOT/name
        if candidate.is_symlink() or hashlib.sha256(candidate.read_bytes()).hexdigest() != hashes.get(name):
            raise RuntimeError('Toolkit source differs from the release manifest: '+name)


def installed_package(name):
    result = run(['/usr/bin/dpkg-query', '-W', '-f=${Status}\t${Version}', name], check=False)
    fields = result.stdout.split('\t')
    return fields[1] if result.returncode == 0 and len(fields) == 2 and fields[0] == 'install ok installed' else None


def background_requirements(config):
    if not installed_package('uuyc') or not all(Path(path).is_file() for path in ('/usr/bin/uuyc', '/usr/bin/uuyc-cli')):
        raise RuntimeError('Background mode requires official uuyc to be installed separately; its installer may affect the existing desktop')
    missing = [name for name in [*PACKAGES, 'dbus-daemon'] if not installed_package(name)]
    if missing:
        raise RuntimeError('Install these system packages separately after review: '+ ' '.join(missing))
    if not Path('/usr/bin/dbus-run-session').is_file():
        raise RuntimeError('dbus-run-session is unavailable; no shared-bus fallback is allowed')
    check_user_manager(config)


def confirm_install(message):
    print(message)
    if not sys.stdin.isatty() or input('Type INSTALL to proceed: ').strip() != 'INSTALL':
        raise RuntimeError('Installation not confirmed')


def write_toolkit(config):
    os.umask(0o022)
    INSTALL_DIR.mkdir(mode=0o755)
    CONFIG.parent.mkdir(mode=0o755)
    for name in ('common.py', 'session.py', 'control.py'):
        target = INSTALL_DIR/name
        with target.open('xb') as handle:
            handle.write((ROOT/name).read_bytes())
        target.chmod(0o755 if name == 'control.py' else 0o644)
    with CONFIG.open('x') as handle:
        json.dump(config, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    CONFIG.chmod(0o644)
    unit = unit_path(config)
    with unit.open('x') as handle:
        handle.write(unit_text(config))
    unit.chmod(0o644)
    os.symlink(str(INSTALL_DIR/'control.py'), '/usr/local/bin/uu-headless')
    run(service_command(config, 'daemon-reload'))
    print('Toolkit '+VERSION+' installed. Not started; boot startup and linger were NOT enabled.')
    print('Next: uu-headless start; then uu-headless access' if is_background(config)
          else 'Next: sudo uu-headless start; then sudo uu-headless access')


def install(args, config):
    if os.geteuid() != 0:
        raise RuntimeError('Install requires sudo, but the desktop runs as the selected non-root user')
    check_host(config)
    no_desktop_conflict(config)
    no_other_mode(config)
    free_resources(config)
    destinations = [INSTALL_DIR, CONFIG.parent, Path('/etc/systemd/system')/UNIT,
                    Path('/etc/systemd/user')/BACKGROUND_UNIT, Path('/usr/local/bin/uu-headless')]
    if any(os.path.lexists(item) for item in destinations):
        raise RuntimeError('Toolkit paths already exist. No files were overwritten; use installed control commands.')
    verify_sources()
    if not unit_path(config).parent.is_dir():
        raise RuntimeError('Systemd unit directory does not exist')
    if is_background(config):
        background_requirements(config)
        confirm_install('Experimental background mode: install toolkit files only. No apt, official installer, service startup, desktop activation, or linger changes.')
        write_toolkit(config)
        return
    installed_version = installed_package('uuyc')
    with tempfile.TemporaryDirectory(prefix='uu-headless-install-', dir='/var/tmp') as temp:
        os.chmod(temp, 0o755)
        targets = list(PACKAGES)
        if args.use_installed_uuyc:
            if not installed_version or not Path('/usr/bin/uuyc').is_file() or not Path('/usr/bin/uuyc-cli').is_file():
                raise RuntimeError('A working official uuyc package is required with --use-installed-uuyc')
            print('Using installed official uuyc '+installed_version)
        else:
            review_dir = Path(args.review_dir).resolve()
            metadata = json.loads((review_dir/'package-review.json').read_text())
            staged = Path(temp)/'uuyc.deb'
            source = review_dir/'uuyc.deb'
            if source.is_symlink():
                raise RuntimeError('Refusing a symlink package')
            # Validate the copied root-owned artifact so a later source change cannot alter apt's input.
            shutil.copyfile(source, staged)
            os.chmod(staged, 0o644)
            actual = check_deb(staged)
            if actual.get('sha256') != metadata.get('sha256') or actual.get('version') != metadata.get('version'):
                raise RuntimeError('Prepared package changed since review')
            if installed_version:
                newer = run(['/usr/bin/dpkg', '--compare-versions', installed_version, 'gt', actual['version']], check=False)
                if newer.returncode == 0:
                    raise RuntimeError('Refusing to downgrade official UU')
                if installed_version != actual['version']:
                    raise RuntimeError('Official UU is already installed at a different version; review and upgrade it separately')
            if not installed_version:
                targets.append(str(staged))
            print('Reviewed official package '+actual['version']+'; local SHA-256 '+actual['sha256'])
        apt = ['/usr/bin/apt-get', '--no-remove', '--no-upgrade', '--no-install-recommends']
        preview = run([*apt, '--simulate', 'install', *targets], timeout=90, env=ENV).stdout
        print(preview)
        match = re.search(r'(\d+) upgraded, (\d+) newly installed, (\d+) to remove', preview)
        if not match or match[1] != '0' or match[3] != '0':
            raise RuntimeError('Dependency plan includes upgrades/removals or is unrecognized; stopped for review')
        print('This will install the listed dependencies and toolkit files. Official UU may enable its socket/service and add an AppArmor profile.')
        print('No firewall ports, Tailscale rules, existing system Node, or account credentials will be changed. The virtual GUI will NOT auto-start.')
        if not sys.stdin.isatty() or input('Type INSTALL to proceed: ').strip() != 'INSTALL':
            raise RuntimeError('Installation not confirmed')
        subprocess.run([*apt, '--yes', 'install', *targets], check=True,
                       env={**ENV, 'DEBIAN_FRONTEND': 'noninteractive', 'NEEDRESTART_MODE': 'l'})
    write_toolkit(config)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare', action='store_true', help='Download the official deb and extract maintenance scripts for review; do not install')
    mode.add_argument('--check', action='store_true', help='Read-only host and conflict checks')
    mode.add_argument('--install', action='store_true', help='Simulate dependencies, ask for confirmation, install without starting')
    parser.add_argument('--review-dir', default=str(ROOT/'artifacts'))
    parser.add_argument('--use-installed-uuyc', action='store_true')
    parser.add_argument('--user')
    parser.add_argument('--mode', choices=('seat', 'background'), default='seat',
                        help='background: experimental user service, no TTY or desktop activation; requires preinstalled dependencies')
    parser.add_argument('--display', type=int, default=99)
    parser.add_argument('--vt', type=int, default=None, help='seat mode only, defaults to 2')
    parser.add_argument('--vnc-port', type=int, default=15900)
    parser.add_argument('--web-port', type=int, default=16080)
    args = parser.parse_args()
    if args.prepare:
        if args.mode == 'background':
            parser.error('background mode uses a separately installed official client; --prepare is not used')
        prepare(Path(args.review_dir).resolve())
    else:
        config = account_config(args)
        if args.check:
            version = check_host(config)
            no_desktop_conflict(config)
            no_other_mode(config)
            free_resources(config)
            if is_background(config):
                background_requirements(config)
            print('Read-only preflight passed for Ubuntu '+version+'; no software installed or session started.')
        else:
            install(args, config)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('Error: '+str(error), file=sys.stderr)
        raise SystemExit(1)
