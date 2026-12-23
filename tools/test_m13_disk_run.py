"""Whole-lifecycle tests: real callers, simulated system utilities, no real image."""
import contextlib
import hashlib
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import m13_attach as attach
import m13_disk_run as disk
import m13_fixture_bridge as bridge
import m13_image_create as creation
import m13_terminal_detach as detach
import m13_terminal_remove as remove

REVISION = 'b' * 40
FSTYPE = {'apfs': 'apfs', 'case-sensitive-apfs': 'apfs', 'exfat': 'exfat', 'fat32': 'msdos'}


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)


def fake_test_output(parent, name):
    """Leave the same source/destination shapes the real Rust tests leave."""
    def tree(label, files, overrides=None):
        for rel, data in files.items():
            put(f'{parent}/{label}/source/{rel}', data)
            put(f'{parent}/{label}/destination/{rel}', (overrides or {}).get(rel, data))
    short = name.rsplit('::', 1)[1]
    if short.startswith('copies_empty'):
        for i, data in enumerate((b'', b'big')):
            put(f'{parent}/one{i}/source', data)
            put(f'{parent}/one{i}/destination', data)
    elif short.startswith('nested_tree'):
        tree('nested', {'nested/file': b'n'})
    elif short.startswith('provider_rejects'):
        put(f'{parent}/reject/source', b'source')
        put(f'{parent}/reject/destination', b'sentinel')
    elif short.startswith('conflict_after'):
        tree('conflict', {'a': b'a', 'b': b'b'}, {'b': b'keep'})
        put(f'{parent}/conflict/source/c', b'c')
    elif short.startswith('cancellation'):
        tree('cancel', {'a': b'7'})
    elif short.startswith('hundreds'):
        tree('many', {f'file{i:03}': bytes([i % 256]) for i in range(201)})
    elif short.startswith('fat32_refuses'):
        put(f'{parent}/limit/source', b'unrelated')
    elif short.startswith('bounded_sequential'):
        for run in range(4):
            tree(f'bench{run}', {f'f{i}': b'x' for i in range(109)})
    else:
        tree('metadata', {'nested/sparse': b's'})


class FakeMac:
    def __init__(self, filesystem):
        self.fs = filesystem
        self.image = self.mount = None
        self.calls = []
        self.fail_test = None
        self.corrupt = False

    def graph(self):
        if self.mount is None:
            return [], [], [], []
        if self.fs in ('exfat', 'fat32'):
            entities = [{'dev-entry': '/dev/disk40'}, {'dev-entry': '/dev/disk40s1', 'mount-point': self.mount}]
            entries = [{'DeviceIdentifier': 'disk40', 'Content': 'FDisk_partition_scheme', 'OSInternal': False,
                        'Partitions': [{'DeviceIdentifier': 'disk40s1', 'Content': 'Windows_NTFS', 'MountPoint': self.mount}]}]
            return entities, entries, [], [('/dev/disk40s1', self.mount)]
        entities = [{'dev-entry': d} for d in ('/dev/disk40', '/dev/disk40s1', '/dev/disk41')]
        entities.append({'dev-entry': '/dev/disk41s1', 'mount-point': self.mount})
        entries = [{'DeviceIdentifier': 'disk40', 'Content': 'GUID_partition_scheme', 'OSInternal': False,
                    'Partitions': [{'DeviceIdentifier': 'disk40s1', 'Content': 'Apple_APFS', 'DiskUUID': 'S'}]},
                   {'DeviceIdentifier': 'disk41', 'APFSPhysicalStores': [{'DeviceIdentifier': 'disk40s1'}],
                    'APFSVolumes': [{'DeviceIdentifier': 'disk41s1', 'VolumeUUID': 'V', 'MountPoint': self.mount, 'MountedSnapshots': []}]}]
        containers = [{'ContainerReference': 'disk41', 'APFSContainerUUID': 'C',
                       'PhysicalStores': [{'DeviceIdentifier': 'disk40s1', 'DiskUUID': 'S'}],
                       'Volumes': [{'DeviceIdentifier': 'disk41s1', 'APFSVolumeUUID': 'V'}]}]
        return entities, entries, containers, [('/dev/disk41s1', self.mount)]

    def run(self, argv, **kwargs):
        self.calls.append(argv)
        entities, entries, containers, mounts = self.graph()
        code, out = 0, b''
        if argv[1:2] == ['create']:
            with open(argv[-1], 'xb') as f:
                f.truncate(remove.EXPECTED_SIZE)
            self.image = argv[-1]
            out = plistlib.dumps([argv[-1]])
        elif argv[1:2] == ['attach']:
            self.mount = argv[argv.index('-mountroot') + 1] + '/' + creation.volume_name(self.fs)
            os.mkdir(self.mount, 0o700)
            os.mkdir(self.mount + '/.Trashes', 0o300)  # system folder the user cannot list
            out = plistlib.dumps({'system-entities': self.graph()[0]})
        elif argv[1:2] == ['detach']:
            assert argv == ['/usr/bin/hdiutil', 'detach', self.mount]
            os.rename(self.mount, os.path.dirname(os.path.dirname(self.mount)) + '/unmounted')
            self.mount = None
        elif argv[:2] == ['/usr/bin/hdiutil', 'info']:
            out = plistlib.dumps({'images': [{'image-path': self.image, 'system-entities': entities}] if self.mount else []})
        elif argv[:2] == ['/usr/sbin/diskutil', 'info']:
            out = plistlib.dumps({'FilesystemType': 'msdos', 'FilesystemName': 'MS-DOS FAT32', 'MountPoint': self.mount})
        elif argv[:2] == ['/usr/sbin/diskutil', 'list']:
            names = [e['dev-entry'][5:] for e in entities]
            out = plistlib.dumps({'AllDisks': names, 'AllDisksAndPartitions': entries})
        elif argv[:2] == ['/usr/sbin/diskutil', 'apfs']:
            out = plistlib.dumps({'Containers': containers})
        elif argv == ['/sbin/mount']:
            out = ''.join(f'{s} on {p} ({FSTYPE[self.fs]}, local)\n' for s, p in mounts).encode()
        elif argv[0] == '/usr/bin/git':
            out = REVISION.encode() + b'\n' if 'rev-parse' in argv else b''
        elif argv[1:] == ['--list']:
            names = bridge.TESTS + bridge.NEXT_TESTS + bridge.BENCHMARK_TESTS + bridge.METADATA_TESTS + bridge.LIMIT_TESTS
            out = ''.join(n + ': test\n' for n in names).encode()
        elif argv[2:3] == ['--exact']:
            if self.fail_test and self.fail_test in argv[1]:
                code, out = 101, b'test result: FAILED'
            else:
                fake_test_output(kwargs['env']['TMPDIR'], argv[1])
                if self.corrupt and 'hundreds' in argv[1]:
                    put(kwargs['env']['TMPDIR'] + '/many/destination/file007', b'WRONG')
                out = b'test result: ok. 1 passed; 0 failed'
        else:
            raise AssertionError(argv)
        return subprocess.CompletedProcess(argv, code, out, b'')

    def count(self, verb):
        return sum(call[1:2] == [verb] for call in self.calls)


def in_process(module, args, sink):
    """Stand-in for the child process: same main(), same stdout descriptor contract."""
    real = {'m13_terminal_detach': detach, 'm13_terminal_remove': remove}[module]
    saved = os.dup(1)
    sys.stdout.flush()
    os.dup2(sink, 1)
    try:
        with open(1, 'w', closefd=False) as out, contextlib.redirect_stdout(out), \
             contextlib.redirect_stderr(io.StringIO()), mock.patch.object(sys, 'argv', [module] + args):
            try:
                real.main()
                return 0
            except SystemExit as stop:
                return stop.code or 0
    finally:
        os.dup2(saved, 1)
        os.close(saved)


class DiskRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive = self.temp.name + '/evidence'
        os.mkdir(self.archive, 0o700)
        deps = self.temp.name + '/repo/target/debug/deps'
        os.makedirs(deps)
        self.binary = deps + '/portstride_platform_macos-test'
        put(self.binary, b'binary')
        os.chmod(self.binary, 0o700)
        self.digest = hashlib.sha256(b'binary').hexdigest()
        self.parents = []

    def go(self, mac, approved=None, probe=False, command=False):
        def mkdtemp(**kwargs):
            holder = tempfile.TemporaryDirectory(**kwargs)
            self.addCleanup(holder.cleanup)
            self.parents.append(holder.name)
            return holder.name
        case = 1 if mac.fs == 'case-sensitive-apfs' else 0
        with contextlib.ExitStack() as s:
            for target, name, value in [
                    (creation, 'EVIDENCE_ROOT', self.archive), (bridge, 'REPO', self.temp.name + '/repo'),
                    (disk, 'run_script', in_process), (disk, 'make_parent', mkdtemp),
                    (detach, 'check_evidence_binding', lambda *a: None), (detach, '_archive', None),
                    (subprocess, 'run', mac.run), (os, 'fpathconf', lambda fd, name: case)]:
                s.enter_context(mock.patch.object(target, name, value))
            s.enter_context(contextlib.redirect_stdout(io.StringIO()))
            return disk.run_disk(mac.fs, self.binary, self.digest, REVISION, mac.fs if approved is None else approved,
                                 probe=probe, command=command)

    def test_every_filesystem_completes_one_full_lifecycle(self):
        for fs in ('apfs', 'case-sensitive-apfs', 'exfat', 'fat32'):
            with self.subTest(fs=fs):
                mac = FakeMac(fs)
                archive = self.go(mac)
                self.assertEqual([mac.count(v) for v in ('create', 'attach', 'detach')], [1, 1, 1])
                self.assertFalse(os.path.exists(mac.image))
                with open(archive + '/removal-output.jsonl') as f:
                    last = json.loads(f.readlines()[-1])
                self.assertEqual(last['kind'], 'removal_verified_name_absent_open_inode_unlinked')
                with open(archive + '/operation-450.json') as f:
                    audit = json.loads(bridge.base64.b64decode(json.load(f)['stdout_base64']))
                self.assertEqual((audit['matched'], audit['expected_conflicts']), (643, 2))

    def test_size_guard_runs_once_and_only_on_fat32(self):
        for fs, expected in (('exfat', 0), ('fat32', 1)):
            with self.subTest(fs=fs):
                mac = FakeMac(fs)
                self.go(mac)
                self.assertEqual(sum('fat32_refuses' in c[1] for c in mac.calls if '--exact' in c), expected)

    def test_failed_size_guard_blocks_detach_and_removal(self):
        mac = FakeMac('fat32')
        mac.fail_test = 'fat32_refuses'
        with self.assertRaises(disk.StageStopped) as stopped:
            self.go(mac)
        self.assertEqual((stopped.exception.stage, mac.count('detach')), ('size guard', 0))
        self.assertTrue(os.path.exists(mac.image))

    def test_approval_for_another_filesystem_does_nothing(self):
        mac = FakeMac('exfat')
        with self.assertRaises(PermissionError):
            self.go(mac, approved='fat32')
        self.assertEqual(mac.calls, [])

    def test_probe_run_completes_lifecycle_without_copy_tests(self):
        for fs in ('exfat', 'fat32'):
            with self.subTest(fs=fs):
                mac = FakeMac(fs)
                archive = self.go(mac, approved=fs + '-probe', probe=True)
                self.assertFalse(any('--exact' in call for call in mac.calls))
                self.assertEqual([mac.count(v) for v in ('create', 'attach', 'detach')], [1, 1, 1])
                self.assertFalse(os.path.exists(mac.image))
                with open(archive + '/operation-450.json') as f:
                    result = json.loads(bridge.base64.b64decode(json.load(f)['stdout_base64']))
                self.assertIn('exclusive_rename', result['compatible'])

    def test_command_run_completes_or_stops_without_engine_tests(self):
        mac = FakeMac('exfat')
        with mock.patch.object(disk.m13_command_check, 'check', return_value={'result': 'passed'}) as check:
            self.go(mac, approved='exfat-command', command=True)
        self.assertTrue(check.call_args.kwargs['portable'])
        self.assertFalse(any('--exact' in call for call in mac.calls))
        self.assertFalse(os.path.exists(mac.image))
        mac = FakeMac('apfs')
        with mock.patch.object(disk.m13_command_check, 'check', side_effect=ValueError('differs')):
            with self.assertRaises(disk.StageStopped) as stopped:
                self.go(mac, approved='apfs-command', command=True)
        self.assertEqual((stopped.exception.stage, mac.count('detach')), ('command check', 0))
        self.assertTrue(os.path.exists(mac.image))

    def test_remounted_volume_blocks_probe_detach(self):
        mac = FakeMac('exfat')
        real = disk.m13_probe.probe
        def swap(mount):
            result = real(mount)
            os.rename(mount, mount + '-old')
            os.mkdir(mount, 0o700)
            return result
        with mock.patch.object(disk.m13_probe, 'probe', side_effect=swap):
            with self.assertRaises(disk.StageStopped) as stopped:
                self.go(mac, approved='exfat-probe', probe=True)
        self.assertEqual((stopped.exception.stage, mac.count('detach')), ('detach', 0))

    def test_probe_and_full_run_approvals_are_not_interchangeable(self):
        for approved, probe, command in (('exfat', True, False), ('exfat-probe', False, False),
                                         ('exfat', False, True), ('exfat-command', False, False),
                                         ('exfat-probe', True, True)):
            mac = FakeMac('exfat')
            with self.assertRaises(PermissionError):
                self.go(mac, approved=approved, probe=probe, command=command)
            self.assertEqual(mac.calls, [])

    def test_failed_copy_test_leaves_disk_attached_and_image_present(self):
        mac = FakeMac('exfat')
        mac.fail_test = 'conflict_after_plan'
        with self.assertRaises(disk.StageStopped) as stopped:
            self.go(mac)
        self.assertEqual(stopped.exception.stage, 'tests:next')
        self.assertEqual(mac.count('detach'), 0)
        self.assertTrue(os.path.exists(mac.image))

    def test_audit_ignores_system_sidecars_but_not_missing_sources(self):
        with tempfile.TemporaryDirectory() as parent:
            for name, data in (('source/a', b'x'), ('destination/a', b'x'), ('source/._a', b'one'),
                               ('destination/._a', b'two'), ('destination/._b', b'no source')):
                os.makedirs(os.path.dirname(parent + '/' + name), exist_ok=True)
                with open(parent + '/' + name, 'xb') as f:
                    f.write(data)
            audit = disk.audit_copies([parent])
            self.assertEqual((audit['matched'], audit['appledouble_ignored'], audit['expected_conflicts']), (1, 2, 0))
            with open(parent + '/destination/unexplained', 'xb'):
                pass
            with self.assertRaises(FileNotFoundError):
                disk.audit_copies([parent])

    def test_corrupt_copy_blocks_detach_and_removal(self):
        mac = FakeMac('case-sensitive-apfs')
        mac.corrupt = True
        with self.assertRaises(disk.StageStopped) as stopped:
            self.go(mac)
        self.assertEqual(stopped.exception.stage, 'audit')
        self.assertEqual(mac.count('detach'), 0)
        self.assertTrue(os.path.exists(mac.image))

    def test_failed_detach_never_reaches_removal(self):
        mac = FakeMac('fat32')
        real = mac.run
        def busy(argv, **kwargs):
            if argv[1:2] == ['detach']:
                mac.calls.append(argv)
                return subprocess.CompletedProcess(argv, 16, b'', b'busy')
            return real(argv, **kwargs)
        mac.run = busy
        with self.assertRaises(disk.StageStopped) as stopped:
            self.go(mac)
        self.assertEqual(stopped.exception.stage, 'detach')
        self.assertEqual(mac.count('detach'), 1)
        self.assertTrue(os.path.exists(mac.image))
        self.assertIn('state is uncertain', str(stopped.exception))

    def test_low_host_space_stops_before_creating_anything(self):
        mac = FakeMac('case-sensitive-apfs')
        with mock.patch.object(disk, 'host_free', return_value=disk.MIN_START_FREE - 1):
            with self.assertRaises(disk.StageStopped) as stopped:
                self.go(mac)
        self.assertEqual(stopped.exception.stage, 'pins')
        self.assertEqual(mac.count('create'), 0)


if __name__ == '__main__':
    unittest.main()
