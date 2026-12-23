#!/usr/bin/env python3
"""Review-only draft for one manifest-bound image; never use without review.

Requires a newly and exclusively created private host evidence file on stdout.
Trust of ancestors, ACLs and absence of concurrent filesystem/mount changes is
essential: unlinkat is name-based, not conditional on an open file's identity.
Run only in ordinary Terminal. Never use force, sudo or automatic retry.
"""
import argparse
import base64
import hashlib
import json
import os
import plistlib
import re
import stat
import sys

import m13_image_create as creation
import m13_terminal_detach as detach

EXPECTED_SIZE = 6 * 1024**3


def check_image(actual, expected, uid):
    if (not actual['regular'] or actual['uid'] != uid or actual['nlink'] != 1
            or actual['size'] != EXPECTED_SIZE or expected.get('size') != EXPECTED_SIZE
            or actual['identity'] != expected.get('identity')):
        raise ValueError('backing image identity or attributes differ')


def check_absence(info, disks, apfs, mounts, mount, devices):
    detach.validate_absence(info, disks, apfs, mounts, mount, devices)


def unlink_once(action):
    action()


def perform_if_approved(approved, live_check, emit, unlink, verify):
    live_check()
    emit({'kind': 'removal_preflight_passed'})
    if not approved:
        return
    live_check()
    emit({'kind': 'removal_started'})
    unlink_once(unlink)
    verify()
    emit({'kind': 'removal_verified_name_absent_open_inode_unlinked'})


def image_state(fd):
    s = os.fstat(fd)
    return {'identity': [s.st_dev, s.st_ino], 'size': s.st_size,
            'uid': s.st_uid, 'nlink': s.st_nlink, 'regular': stat.S_ISREG(s.st_mode)}


def read_private(fd, digest):
    s = os.fstat(fd)
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_nlink != 1 or stat.S_IMODE(s.st_mode) != 0o600:
        raise ValueError('private record identity or permissions invalid')
    os.lseek(fd, 0, os.SEEK_SET)
    with os.fdopen(os.dup(fd), 'rb') as f:
        raw = f.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('private record fingerprint differs')
    return [json.loads(line) for line in raw.splitlines()]


def verify_detach_evidence(records, root, filesystem='apfs'):
    # Recovery detach never authorizes removal, so the mode must be recorded as normal.
    if not records or records[0].get('kind') != 'prerequisites_checked' or records[0].get('recovery') is not False:
        raise ValueError('normal detach not recorded; recovery detach cannot authorize removal')
    records = records[1:]
    if len(records) != 15 or records[4].get('kind') != 'preflight_passed' or records[14].get('kind') != 'detach_verified':
        raise ValueError('detach record incomplete')
    evidence = records[4].get('evidence', {})
    image = root + '/image.dmg'
    mount = creation.mount_path(root, filesystem)
    devices = evidence.get('devices')
    if evidence.get('image') != image or evidence.get('mount') != mount or not isinstance(devices, list) or not devices or any(not isinstance(d, str) or not re.fullmatch(r'disk\d+(s\d+)*', d) for d in devices):
        raise ValueError('detach record does not bind image and mount')
    expected_commands = [
        ['/usr/bin/hdiutil', 'info', '-plist'], ['/usr/sbin/diskutil', 'list', '-plist'],
        ['/usr/sbin/diskutil', 'apfs', 'list', '-plist'], ['/sbin/mount'],
    ]
    for offset in (0, 5):
        for index, cmd in enumerate(expected_commands):
            if records[offset + index].get('argv') != cmd or records[offset + index].get('exit_code') != 0:
                raise ValueError('detach preflight record incomplete')
    if records[9].get('argv') != ['/usr/bin/hdiutil', 'detach', mount] or records[9].get('exit_code') != 0:
        raise ValueError('detach operation not verified')
    post_cmds = [expected_commands[0], expected_commands[3], expected_commands[1], expected_commands[2]]
    for index, cmd in enumerate(post_cmds, 10):
        if records[index].get('argv') != cmd or records[index].get('exit_code') != 0:
            raise ValueError('detach postcheck record incomplete')
    def payload(i):
        return base64.b64decode(records[i]['stdout_base64'], validate=True)
    for indexes in ((0, 1, 2, 3), (5, 6, 7, 8)):
        graph = detach.validate_topology(plistlib.loads(payload(indexes[0])), plistlib.loads(payload(indexes[1])),
                                         plistlib.loads(payload(indexes[2])), detach.parse_mounts(payload(indexes[3])), image, mount, filesystem)
        if set(graph) != set(devices):
            raise ValueError('detach graph differs from recorded evidence')
    check_absence(plistlib.loads(payload(10)), plistlib.loads(payload(12)), plistlib.loads(payload(13)), detach.parse_mounts(payload(11)), mount, devices)
    return mount, tuple(devices)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_directory')
    parser.add_argument('detach_evidence')
    parser.add_argument('--manifest-sha256', required=True)
    parser.add_argument('--detach-evidence-sha256', required=True)
    parser.add_argument('--filesystem', choices=tuple(creation.FILESYSTEMS), default='apfs')
    parser.add_argument('--approved-remove', action='store_true')
    args = parser.parse_args()
    if any(not re.fullmatch(r'[0-9a-f]{64}', x) for x in (args.manifest_sha256, args.detach_evidence_sha256)):
        parser.error('full reviewed fingerprints required')
    parent, name = os.path.split(args.run_directory)
    if os.path.dirname(parent) != '/private/tmp' or not os.path.basename(parent).startswith('portstride-m13-parent-') or not re.fullmatch(r'portstride-m13-[0-9a-f]{32}', name):
        parser.error('not an M1.3 private run')
    sink_bound = False
    try:
        detach.validate_evidence_sink()
        p = os.open(parent, detach.DIR)
        r = os.open(name, detach.DIR, dir_fd=p)
        m = os.open('manifest.jsonl', detach.FILE, dir_fd=r)
        image = os.open('image.dmg', detach.FILE, dir_fd=r)
        evidence = os.open(args.detach_evidence, detach.FILE)
        try:
            sink = os.fstat(1)
            for fd in (p, r):
                s = os.fstat(fd)
                if s.st_uid != os.geteuid() or s.st_mode & 0o077:
                    raise ValueError('run is not private')
            for fd in (m, image, evidence):
                s = os.fstat(fd)
                if (sink.st_dev, sink.st_ino) == (s.st_dev, s.st_ino):
                    raise ValueError('evidence sink aliases protected file')
            if sink.st_dev != os.fstat(image).st_dev:
                raise ValueError('evidence sink is not on the backing host filesystem')
            sink_bound = True
            manifest = read_private(m, args.manifest_sha256)
            result = read_private(evidence, args.detach_evidence_sha256)
            if (len(manifest) < 5 or manifest[0].get('run') != name
                    or manifest[0].get('state') != 'prepared'
                    or manifest[1] != {'state': 'command_returned', 'exit_code': 0}
                    or manifest[2].get('state') != 'created'
                    or manifest[3].get('state') != 'attach_started'
                    or manifest[4].get('state') != 'attachment_preliminary'
                    or manifest[0].get('requested_filesystem', 'apfs') != args.filesystem
                    or manifest[4].get('mount') != creation.mount_path(args.run_directory, args.filesystem)):
                raise ValueError('invalid manifest provenance')
            for fd, key in ((p, 'parent'), (r, 'root'), (m, 'manifest')):
                s = os.fstat(fd)
                if [s.st_dev, s.st_ino] != manifest[0].get(key):
                    raise ValueError('run identity differs')
            expected = manifest[2]
            mount, devices = verify_detach_evidence(result, args.run_directory, args.filesystem)
            def check_binding():
                for parent_fd, child, fd, ident, flags in ((p, name, r, manifest[0]['root'], detach.DIR),
                                                           (r, 'manifest.jsonl', m, manifest[0]['manifest'], detach.FILE),
                                                           (r, 'image.dmg', image, expected['identity'], detach.FILE)):
                    verify_fd = detach.open_bound(parent_fd, child, flags, ident)
                    os.close(verify_fd)
                named = os.stat(parent, follow_symlinks=False)
                if [named.st_dev, named.st_ino] != manifest[0]['parent']:
                    raise ValueError('parent binding changed')
                check_image(image_state(image), expected, os.geteuid())
                read_private(m, args.manifest_sha256)
                read_private(evidence, args.detach_evidence_sha256)
            def live_check():
                check_binding()
                info = plistlib.loads(detach.command(['/usr/bin/hdiutil', 'info', '-plist']))
                disks = plistlib.loads(detach.command(['/usr/sbin/diskutil', 'list', '-plist']))
                apfs = plistlib.loads(detach.command(['/usr/sbin/diskutil', 'apfs', 'list', '-plist']))
                mounts = detach.parse_mounts(detach.command(['/sbin/mount']))
                check_absence(info, disks, apfs, mounts, mount, devices)
                check_binding()
            def verify_removed():
                held_after = os.fstat(image)
                if ([held_after.st_dev, held_after.st_ino] != expected['identity']
                        or held_after.st_nlink != 0):
                    raise ValueError('open image identity or link count does not confirm removal')
                try:
                    os.stat('image.dmg', dir_fd=r, follow_symlinks=False)
                except FileNotFoundError:
                    return
                raise ValueError('removed name still exists')
            # Not inode-conditional: the trusted-parent/no-concurrent-writer assumption is mandatory.
            perform_if_approved(args.approved_remove, live_check, detach.emit,
                                lambda: os.unlink('image.dmg', dir_fd=r), verify_removed)
        finally:
            for fd in (evidence, image, m, r, p):
                os.close(fd)
    except Exception as exc:
        if sink_bound:
            try:
                detach.emit({'kind': 'removal_stopped_or_uncertain', 'error': str(exc)})
            except Exception:
                pass
        # Do not emit to an unvalidated sink on early failure.
        print('removal stopped or uncertain: ' + str(exc), file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
