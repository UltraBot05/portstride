#!/usr/bin/env python3
"""Retain immutable private evidence snapshots; never removes or alters sources.

Run only with trusted ancestors and no concurrent writers. A failed copy can
leave a partial, untrusted snapshot; retain it for manual review, do not retry
under the same name. Snapshots are not backups or authority to delete images.
"""
import argparse
import base64
import json
import hashlib
import os
import re
import stat

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
MAX_BYTES = 64 * 1024 * 1024


def private_dir(path):
    fd = os.open(path, DIR)
    s = os.fstat(fd)
    named = os.stat(path, follow_symlinks=False)
    if s.st_uid != os.geteuid() or stat.S_IMODE(s.st_mode) & 0o077 or (s.st_dev, s.st_ino) != (named.st_dev, named.st_ino):
        os.close(fd)
        raise ValueError('evidence directory is not private or changed')
    return fd


def new_run(parent, name):
    if not re.fullmatch(r'run-[0-9a-f]{32}', name):
        raise ValueError('invalid run identifier')
    fd = private_dir(parent)
    try:
        os.mkdir(name, 0o700, dir_fd=fd)
        child = os.open(name, DIR, dir_fd=fd)
        try:
            s = os.fstat(child)
            named = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if s.st_uid != os.geteuid() or stat.S_IMODE(s.st_mode) & 0o077 or (s.st_dev, s.st_ino) != (named.st_dev, named.st_ino):
                raise ValueError('created run directory changed')
            os.fsync(child)
        finally:
            os.close(child)
        os.fsync(fd)
    finally:
        os.close(fd)
    return os.path.join(parent, name)


def copy_stream(source, destination):
    digest = hashlib.sha256()
    total = 0
    while data := os.read(source, 1024 * 1024):
        total += len(data)
        if total > MAX_BYTES:
            raise ValueError('evidence exceeds size limit')
        digest.update(data)
        view = memoryview(data)
        while view:
            try:
                count = os.write(destination, view)
            except InterruptedError:
                continue
            if count <= 0:
                raise OSError('snapshot write made no progress')
            view = view[count:]
    return digest.hexdigest()


def snapshot(root, source, name, expected_digest):
    if not re.fullmatch(r'(manifest|operation|benchmark|review)-[0-9]{3}\.(json|jsonl|txt|plist)', name):
        raise ValueError('invalid evidence name')
    if not re.fullmatch(r'[0-9a-f]{64}', expected_digest):
        raise ValueError('expected source digest required')
    root_fd = private_dir(root)
    try:
        source_fd = os.open(source, FILE)
        try:
            before = os.fstat(source_fd)
            if not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid() or before.st_nlink != 1 or before.st_size > MAX_BYTES:
                raise ValueError('source is not an eligible private evidence file')
            digest = hashlib.sha256()
            total = 0
            while data := os.read(source_fd, 1024 * 1024):
                total += len(data)
                if total > MAX_BYTES:
                    raise ValueError('evidence exceeds size limit')
                digest.update(data)
            if digest.hexdigest() != expected_digest:
                raise ValueError('source digest mismatch')
            os.lseek(source_fd, 0, os.SEEK_SET)
            out = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=root_fd)
            try:
                copied_digest = copy_stream(source_fd, out)
                os.fsync(out)
                after = os.fstat(source_fd)
                if copied_digest != expected_digest or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise ValueError('source changed during snapshot; preserve snapshot for review')
                os.lseek(out, 0, os.SEEK_SET)
                readback = hashlib.sha256()
                readback_size = 0
                while data := os.read(out, 1024 * 1024):
                    readback_size += len(data)
                    if readback_size > MAX_BYTES:
                        raise ValueError('snapshot exceeds size limit')
                    readback.update(data)
                out_stat = os.fstat(out)
                named = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
                if readback.hexdigest() != expected_digest or readback_size != before.st_size or (out_stat.st_dev, out_stat.st_ino) != (named.st_dev, named.st_ino):
                    raise ValueError('snapshot readback failed; preserve for review')
            finally:
                os.close(out)
            marker = os.open(name + '.complete', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=root_fd)
            try:
                data = (expected_digest + '\n').encode()
                while data:
                    try:
                        count = os.write(marker, data)
                    except InterruptedError:
                        continue
                    if count <= 0:
                        raise OSError('completion marker write made no progress')
                    data = data[count:]
                os.fsync(marker)
            finally:
                os.close(marker)
            os.fsync(root_fd)
            return copied_digest
        finally:
            os.close(source_fd)
    finally:
        os.close(root_fd)


def store_command(root, name, argv, exit_code, stdout, stderr):
    """Store complete command output; failure leaves the record untrusted."""
    if not re.fullmatch(r'operation-[0-9]{3}\.json', name):
        raise ValueError('invalid operation record name')
    data = json.dumps({'argv': argv, 'exit_code': exit_code,
                       'stdout_base64': base64.b64encode(stdout).decode('ascii'),
                       'stderr_base64': base64.b64encode(stderr).decode('ascii')}, sort_keys=True).encode()
    if len(data) > MAX_BYTES:
        raise ValueError('operation record exceeds size limit')
    root_fd = private_dir(root)
    try:
        fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=root_fd)
        try:
            remaining = memoryview(data)
            while remaining:
                try:
                    count = os.write(fd, remaining)
                except InterruptedError:
                    continue
                if count <= 0:
                    raise OSError('operation record write made no progress')
                remaining = remaining[count:]
            os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
            received = bytearray()
            while part := os.read(fd, 1024 * 1024):
                received.extend(part)
                if len(received) > MAX_BYTES:
                    raise ValueError('operation record exceeds size limit')
            named = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
            actual = os.fstat(fd)
            if bytes(received) != data or (named.st_dev, named.st_ino) != (actual.st_dev, actual.st_ino):
                raise ValueError('operation record readback failed')
        finally:
            os.close(fd)
        marker = os.open(name + '.complete', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=root_fd)
        try:
            value = (hashlib.sha256(data).hexdigest() + '\n').encode()
            written = 0
            while written < len(value):
                try:
                    count = os.write(marker, value[written:])
                except InterruptedError:
                    continue
                if count <= 0:
                    raise OSError('operation marker write made no progress')
                written += count
            os.fsync(marker)
        finally:
            os.close(marker)
        os.fsync(root_fd)
        return hashlib.sha256(data).hexdigest()
    finally:
        os.close(root_fd)


def checkpoint(root, name, expected_digest):
    """Check a completed archive before a later lifecycle operation."""
    if not re.fullmatch(r'(manifest|operation|benchmark|review)-[0-9]{3}\.(json|jsonl|txt|plist)', name):
        raise ValueError('invalid checkpoint name')
    root_fd = private_dir(root)
    try:
        for item in (name, name + '.complete'):
            fd = os.open(item, FILE, dir_fd=root_fd)
            try:
                s = os.fstat(fd)
                if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_nlink != 1 or stat.S_IMODE(s.st_mode) != 0o600:
                    raise ValueError('checkpoint is not private')
            finally:
                os.close(fd)
        with os.fdopen(os.open(name + '.complete', FILE, dir_fd=root_fd), 'rb') as f:
            marker = f.read(66)
        if marker != (expected_digest + '\n').encode():
            raise ValueError('checkpoint marker mismatch')
        digest = hashlib.sha256()
        total = 0
        with os.fdopen(os.open(name, FILE, dir_fd=root_fd), 'rb') as f:
            while part := f.read(1024 * 1024):
                total += len(part)
                if total > MAX_BYTES:
                    raise ValueError('checkpoint exceeds size limit')
                digest.update(part)
        if digest.hexdigest() != expected_digest:
            raise ValueError('checkpoint digest mismatch')
        return expected_digest
    finally:
        os.close(root_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    new = sub.add_parser('new-run')
    new.add_argument('run_id')
    copy = sub.add_parser('snapshot')
    copy.add_argument('run_id')
    copy.add_argument('source')
    copy.add_argument('name')
    copy.add_argument('--sha256', required=True)
    args = parser.parse_args()
    base = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'ignore', 'm13-evidence'))
    if args.action == 'new-run':
        print(new_run(base, args.run_id))
    else:
        if not re.fullmatch(r'run-[0-9a-f]{32}', args.run_id):
            parser.error('invalid run identifier')
        print(snapshot(os.path.join(base, args.run_id), args.source, args.name, args.sha256))


if __name__ == '__main__':
    main()
