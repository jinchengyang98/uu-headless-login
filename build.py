#!/usr/bin/env python3
"""Build only an explicit, reviewed source manifest; never archive runtime data."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

from common import VERSION

FILES = ('README.md', 'README.zh-CN.md', 'requirements.txt', '.gitignore', 'common.py',
         'install.py', 'session.py', 'control.py', 'build.py', 'tests/test_toolkit.py')


def build(manifest_only=False):
    root = Path(__file__).resolve().parent
    payloads = {}
    for name in FILES:
        file = root/name
        if file.is_symlink():
            raise RuntimeError('Symlinks cannot be packaged: '+name)
        payloads[name] = file.read_bytes()
    manifest = {name: hashlib.sha256(data).hexdigest() for name, data in payloads.items()}
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True)+'\n').encode()
    (root/'SHA256SUMS.json').write_bytes(manifest_bytes)
    if manifest_only:
        print('Updated source manifest only; existing release archives were not modified.')
        return
    output = root.parent/'uu-headless-login-dist'
    output.mkdir(exist_ok=True)
    payloads['SHA256SUMS.json'] = manifest_bytes
    target = output/('uu-headless-login-'+VERSION+'.zip')
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(payloads.items()):
            info = zipfile.ZipInfo('uu-headless-login/'+name, date_time=(2026, 11, 29, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    with zipfile.ZipFile(target) as archive:
        if archive.testzip() is not None:
            raise RuntimeError('ZIP checksum verification failed')
        expected = {'uu-headless-login/'+name for name in payloads}
        if set(archive.namelist()) != expected:
            raise RuntimeError('Unexpected ZIP member')
        for name, digest in manifest.items():
            if hashlib.sha256(archive.read('uu-headless-login/'+name)).hexdigest() != digest:
                raise RuntimeError('Manifest verification failed')
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (output/(target.name+'.sha256')).write_text(digest+'  '+target.name+'\n')
    (output/'SHA256SUMS.json').write_bytes(manifest_bytes)
    print('Archive: '+str(target))
    print('Files: '+str(len(payloads))+'; bytes: '+str(target.stat().st_size))
    print('SHA-256: '+digest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest-only', action='store_true', help='Refresh source checksums without replacing a release ZIP')
    build(manifest_only=parser.parse_args().manifest_only)
