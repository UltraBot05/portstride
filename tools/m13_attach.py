#!/usr/bin/env python3
"""Draft attach-only procedure. Independent review and explicit approval required.

The result is preliminary, not authority to write or detach. The operator must
ensure trusted directory ancestors and ACLs, and exclude concurrent writers.
"""
import argparse
import base64
import hashlib
import m13_evidence as evidence
import m13_image_create as creation
import json
import os
import plistlib
import stat
import subprocess
from m13_attachment_evidence import correlate

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


# Filesystem type names reported by the macOS mount table.
MOUNT_TYPES = {'apfs': 'apfs', 'case-sensitive-apfs': 'apfs', 'exfat': 'exfat', 'fat32': 'msdos'}


def ident(fd):
    s = os.fstat(fd)
    return [s.st_dev, s.st_ino]


def bound(parent, name, fd, expected):
    s = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if [s.st_dev, s.st_ino] != expected or ident(fd) != expected:
        raise ValueError('identity or binding changed')


def write_all(fd, data):
    while data:
        try:
            count = os.write(fd, data)
        except InterruptedError:
            continue
        if count <= 0:
            raise OSError('manifest write made no progress')
        data = data[count:]


def archive_path(root):
    name = os.path.basename(root)
    if not name.startswith('portstride-m13-'):
        raise ValueError('invalid run name')
    return os.path.join(creation.EVIDENCE_ROOT, 'run-' + name.removeprefix('portstride-m13-'))


def require_creation_checkpoint(root, records, require_current=True):
    archive = archive_path(root)
    manifest_path = os.path.join(root, 'manifest.jsonl')
    for number in (1, 2, 3):
        name = f'manifest-{number:03}.jsonl'
        path = os.path.join(archive, name)
        with open(path, 'rb') as source:
            raw = source.read(evidence.MAX_BYTES + 1)
        digest = hashlib.sha256(raw).hexdigest()
        evidence.checkpoint(archive, name, digest)
    with open(manifest_path, 'rb') as source:
        current = source.read(evidence.MAX_BYTES + 1)
    if (require_current and current != raw) or len(current) > evidence.MAX_BYTES:
        raise ValueError('creation manifest checkpoint differs')
    expected = creation.create_command(records[0].get('requested_filesystem', 'apfs'), root + '/image.dmg')
    for number in (1, 2, 3):
        name = f'operation-{number:03}.json'
        with open(os.path.join(archive, name), 'rb') as source:
            data = source.read(evidence.MAX_BYTES + 1)
        evidence.checkpoint(archive, name, hashlib.sha256(data).hexdigest())
        operation = json.loads(data)
        if operation.get('exit_code') != 0 or operation.get('argv') != (expected if number == 3 else ['/usr/bin/hdiutil', 'info', '-plist']):
            raise ValueError('creation operation checkpoint invalid')
        if number < 3:
            info = plistlib.loads(base64.b64decode(operation['stdout_base64'], validate=True))
            if not isinstance(info, dict) or info.get('images') != []:
                raise ValueError('creation inventory checkpoint invalid')
    return archive


def plist_command(command, archive=None, number=None):
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    except OSError as error:
        if archive is not None:
            digest = evidence.store_command(archive, f'operation-{number:03}.json', command, None, b'', str(error).encode())
            evidence.checkpoint(archive, f'operation-{number:03}.json', digest)
        raise
    if archive is not None:
        digest = evidence.store_command(archive, f'operation-{number:03}.json', command, result.returncode, result.stdout, result.stderr)
        evidence.checkpoint(archive, f'operation-{number:03}.json', digest)
    if result.returncode:
        raise RuntimeError('utility failed; retain all artifacts and inspect manually')
    result = plistlib.loads(result.stdout)
    if not isinstance(result, dict):
        raise ValueError('unexpected plist')
    return result


def verify_mount(mount, archive, filesystem):
    argv = ['/sbin/mount']
    result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    digest = evidence.store_command(archive, 'operation-007.json', argv, result.returncode, result.stdout, result.stderr)
    evidence.checkpoint(archive, 'operation-007.json', digest)
    if result.returncode:
        raise ValueError('mount observation unavailable')
    lines = [line for line in result.stdout.decode('utf-8').splitlines() if ' on ' + mount + ' (' in line]
    expected = MOUNT_TYPES[filesystem]
    if len(lines) != 1 or ' (' + expected + ',' not in lines[0]:
        raise ValueError('mount filesystem differs or is ambiguous')
    if filesystem == 'fat32':
        # The mount table reports only the FAT family, not its subtype.
        info = plist_command(['/usr/sbin/diskutil', 'info', '-plist', mount], archive, 8)
        if info.get('MountPoint') != mount or 'FAT32' not in str(info.get('FilesystemName')):
            raise ValueError('FAT32 subtype not established')
    fd = os.open(mount, DIR)
    try:
        seen = ident(fd)
        if os.fpathconf(fd, 11) != (1 if filesystem == 'case-sensitive-apfs' else 0):
            raise ValueError('case behavior differs')
        return {'identity': seen, 'filesystem': expected}
    finally:
        os.close(fd)


def attach(root):
    parent, name = os.path.split(root)
    if os.path.dirname(parent) != '/private/tmp' or not os.path.basename(parent).startswith('portstride-m13-parent-') or not name.startswith('portstride-m13-'):
        raise ValueError('unexpected run location')
    parent_fd = os.open(parent, DIR)
    try:
        p = os.fstat(parent_fd)
        if p.st_uid != os.geteuid() or p.st_mode & 0o077:
            raise ValueError('untrusted parent')
        root_fd = os.open(name, DIR, dir_fd=parent_fd)
        try:
            r = os.fstat(root_fd)
            if r.st_uid != os.geteuid() or r.st_mode & 0o077 or set(os.listdir(root_fd)) != {'manifest.jsonl', 'image.dmg'}:
                raise ValueError('unexpected run directory')
            image_fd = os.open('image.dmg', FILE, dir_fd=root_fd)
            try:
                manifest_fd = os.open('manifest.jsonl', os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root_fd)
                try:
                    for fd in (image_fd, manifest_fd):
                        s = os.fstat(fd)
                        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_nlink != 1:
                            raise ValueError('unsafe file identity')
                    with os.fdopen(os.dup(manifest_fd), 'r', encoding='utf-8') as manifest:
                        records = [json.loads(line) for line in manifest]
                    if len(records) != 3 or records[0].get('version') != 1 or records[0].get('run') != name or records[0].get('image') != 'image.dmg' or records[0].get('state') != 'prepared' or records[1] != {'state': 'command_returned', 'exit_code': 0} or records[2].get('state') != 'created':
                        raise ValueError('unexpected manifest')
                    first = records[0]
                    archive = require_creation_checkpoint(root, records)
                    def revalidate():
                        if ident(parent_fd) != first['parent']:
                            raise ValueError('parent changed')
                        bound(parent_fd, name, root_fd, first['root'])
                        bound(root_fd, 'manifest.jsonl', manifest_fd, first['manifest'])
                        bound(root_fd, 'image.dmg', image_fd, records[2]['identity'])
                        named_parent = os.stat(parent, follow_symlinks=False)
                        if [named_parent.st_dev, named_parent.st_ino] != first['parent']:
                            raise ValueError('parent binding changed')
                    revalidate()
                    image_path = root + '/image.dmg'
                    before = plist_command(['/usr/bin/hdiutil', 'info', '-plist'], archive, 4)
                    images = before.get('images')
                    if not isinstance(images, list) or images:
                        raise ValueError('existing attachments or unavailable info; backing aliases cannot be excluded')
                    os.mkdir('mounts', 0o700, dir_fd=root_fd)
                    mount_fd = os.open('mounts', DIR, dir_fd=root_fd)
                    try:
                        mount_identity = ident(mount_fd)
                        revalidate()
                        bound(root_fd, 'mounts', mount_fd, mount_identity)
                        def record(value):
                            write_all(manifest_fd, (json.dumps(value, sort_keys=True) + '\n').encode())
                            os.fsync(manifest_fd)
                        record({'state': 'attach_started', 'mount_root': mount_identity})
                        with os.fdopen(os.dup(manifest_fd), 'a') as snapshot_manifest:
                            creation.manifest_checkpoint(archive, snapshot_manifest, root + '/manifest.jsonl', 4)
                        attached = plist_command(['/usr/bin/hdiutil', 'attach', '-plist', '-nobrowse', '-noautoopen', '-mountroot', root + '/mounts', image_path], archive, 5)
                        live = plist_command(['/usr/bin/hdiutil', 'info', '-plist'], archive, 6)
                        revalidate()
                        bound(root_fd, 'mounts', mount_fd, mount_identity)
                        if not isinstance(live.get('images'), list) or len(live['images']) != 1:
                            raise ValueError('ambiguous live attachments')
                        mount = correlate(image_path, root + '/mounts', attached, live)
                        observed = verify_mount(mount, archive, first.get('requested_filesystem', 'apfs'))
                        record({'state': 'attachment_preliminary', 'mount': mount, 'mount_identity': observed['identity'], 'filesystem': observed['filesystem']})
                        with os.fdopen(os.dup(manifest_fd), 'a') as snapshot_manifest:
                            creation.manifest_checkpoint(archive, snapshot_manifest, root + '/manifest.jsonl', 5)
                        return mount
                    finally:
                        os.close(mount_fd)
                finally:
                    os.close(manifest_fd)
            finally:
                os.close(image_fd)
        finally:
            os.close(root_fd)
    finally:
        os.close(parent_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_directory')
    parser.add_argument('--execute-approved-attachment', action='store_true')
    args = parser.parse_args()
    if not args.execute_approved_attachment:
        parser.error('separate attachment approval is required')
    print('Preliminary correlation only; do not write or detach:', attach(args.run_directory))


if __name__ == '__main__':
    main()
