#!/usr/bin/env python3
"""Create one disposable image only after explicit approval and independent review.

The operator must verify trusted ancestors, ACLs and absence of concurrent writers.
This helper does not explicitly request attachment, detach or remove images,
and does not verify APFS case behavior or internal utility behavior.
"""
import argparse
import json
import os
import secrets
import tempfile
import stat
import subprocess

MIN_FREE = 8 * 1024**3 + 64 * 1024**2
FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def identity(fd):
    s = os.fstat(fd)
    return [s.st_dev, s.st_ino]


def record(manifest, value):
    manifest.write(json.dumps(value, sort_keys=True) + '\n')
    manifest.flush()
    os.fsync(manifest.fileno())


def create(parent):
    """Create and initialize one image; leave every artifact on all outcomes."""
    if os.path.dirname(parent) != '/private/tmp' or not os.path.basename(parent).startswith('portstride-m13-parent-'):
        raise ValueError('parent must be a dedicated private temporary directory')
    named_parent = os.lstat(parent)
    if not stat.S_ISDIR(named_parent.st_mode) or named_parent.st_uid != os.geteuid() or named_parent.st_mode & 0o077:
        raise ValueError('parent must be an owned private directory, not a symlink')
    parent_fd = os.open(parent, FLAGS)
    try:
        if identity(parent_fd) != [named_parent.st_dev, named_parent.st_ino]:
            raise ValueError('parent identity changed')
        if os.listdir(parent_fd):
            raise ValueError('dedicated parent must be empty')
        space = os.fstatvfs(parent_fd)
        if space.f_bavail * space.f_frsize < MIN_FREE:
            raise ValueError('insufficient host free space')
        name = 'portstride-m13-' + secrets.token_hex(16)
        os.mkdir(name, 0o700, dir_fd=parent_fd)
        root_fd = os.open(name, FLAGS, dir_fd=parent_fd)
        try:
            named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            root_stat = os.fstat(root_fd)
            if identity(root_fd) != [named.st_dev, named.st_ino] or root_stat.st_uid != os.geteuid() or root_stat.st_mode & 0o077:
                raise ValueError('run directory identity or mode changed')
            fd = os.open('manifest.jsonl', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=root_fd)
            with os.fdopen(fd, 'w', encoding='utf-8') as manifest:
                record(manifest, {'version': 1, 'run': name, 'parent': identity(parent_fd), 'root': identity(root_fd), 'manifest': identity(manifest.fileno()), 'image': 'image.dmg', 'state': 'prepared'})
                # The path remains safe only under the explicitly trusted-parent assumption.
                root_path = os.path.join(os.path.abspath(parent), name)
                image_path = os.path.join(root_path, 'image.dmg')
                try:
                    os.stat('image.dmg', dir_fd=root_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise ValueError('image path already exists')
                current = os.stat(root_path, follow_symlinks=False)
                if [current.st_dev, current.st_ino] != identity(root_fd):
                    raise ValueError('run directory binding changed')
                command = ['/usr/bin/hdiutil', 'create', '-size', '6g', '-type', 'UDIF', '-fs', 'APFS', '-volname', 'PortstrideM13', '-plist', image_path]
                try:
                    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
                except OSError as error:
                    record(manifest, {'state': 'command_error', 'errno': error.errno})
                    raise
                record(manifest, {'state': 'command_returned', 'exit_code': result.returncode})
                if result.returncode:
                    raise RuntimeError('image creation failed; retain run for review')
                image_fd = os.open('image.dmg', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root_fd)
                try:
                    s = os.fstat(image_fd)
                    named_image = os.stat('image.dmg', dir_fd=root_fd, follow_symlinks=False)
                    if identity(image_fd) != [named_image.st_dev, named_image.st_ino] or not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_uid != os.geteuid():
                        raise ValueError('image identity is unsafe')
                    record(manifest, {'state': 'created', 'identity': identity(image_fd), 'size': s.st_size, 'allocated_bytes': s.st_blocks * 512})
                finally:
                    os.close(image_fd)
            return root_path
        finally:
            os.close(root_fd)
    finally:
        os.close(parent_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute-approved-creation', action='store_true')
    args = parser.parse_args()
    if not args.execute_approved_creation:
        parser.error('explicit creation approval and --execute-approved-creation are required')
    parent = tempfile.mkdtemp(prefix='portstride-m13-parent-', dir='/private/tmp')
    print('Retained private parent:', parent, flush=True)
    print(create(parent))


if __name__ == '__main__':
    main()
