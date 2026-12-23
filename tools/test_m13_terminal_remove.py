import unittest
import io
import sys
import base64
from types import SimpleNamespace
from unittest.mock import patch

import m13_terminal_remove as remove


class RemovalPolicyTests(unittest.TestCase):
    def test_rejects_wrong_image_identity_or_attributes(self):
        expected = {"identity": [1, 2], "size": 6442450944}
        valid = {"identity": [1, 2], "size": 6442450944, "uid": 501, "nlink": 1, "regular": True}
        remove.check_image(valid, expected, 501)
        for key, value in [("identity", [1, 3]), ("size", 4), ("uid", 0), ("nlink", 2), ("regular", False)]:
            modified = dict(valid, **{key: value})
            with self.assertRaises(ValueError):
                remove.check_image(modified, expected, 501)

    def test_rejects_missing_or_malformed_absence_proof(self):
        with self.assertRaises(ValueError):
            remove.check_absence({}, {}, {}, [], "/fixture/mount", ("disk4",))

    def test_ambiguous_unlink_is_never_retried(self):
        calls = []
        def fail():
            calls.append(1)
            raise OSError("injected")
        with self.assertRaises(OSError):
            remove.unlink_once(fail)
        self.assertEqual(len(calls), 1)

    def test_preflight_only_never_unlinks(self):
        events = []
        remove.perform_if_approved(False, lambda: events.append('check'), events.append,
                                   lambda: events.append('unlink'), lambda: events.append('verify'))
        self.assertEqual(events, ['check', {'kind': 'removal_preflight_passed'}])

    def test_second_guard_failure_never_unlinks(self):
        events = []
        def check():
            events.append('check')
            if events.count('check') == 2:
                raise ValueError('substituted')
        with self.assertRaises(ValueError):
            remove.perform_if_approved(True, check, events.append,
                                       lambda: events.append('unlink'), lambda: events.append('verify'))
        self.assertNotIn('unlink', events)

    def test_approved_unlink_once_with_postverification(self):
        events = []
        remove.perform_if_approved(True, lambda: events.append('check'), events.append,
                                   lambda: events.append('unlink'), lambda: events.append('verify'))
        self.assertEqual(events, ['check', {'kind': 'removal_preflight_passed'}, 'check',
                                  {'kind': 'removal_started'}, 'unlink', 'verify',
                                  {'kind': 'removal_verified_name_absent_open_inode_unlinked'}])

    def test_unlink_error_cannot_claim_success_or_retry(self):
        events = []
        def fail():
            events.append('unlink')
            raise OSError('unknown')
        with self.assertRaises(OSError):
            remove.perform_if_approved(True, lambda: events.append('check'), events.append,
                                       fail, lambda: events.append('verify'))
        self.assertEqual(events.count('unlink'), 1)
        self.assertNotIn('verify', events)
        self.assertNotIn({'kind': 'removal_verified_name_absent_open_inode_unlinked'}, events)

    def test_postcondition_failure_cannot_claim_success(self):
        events = []
        def fail():
            raise ValueError('name changed')
        with self.assertRaises(ValueError):
            remove.perform_if_approved(True, lambda: None, events.append, lambda: None, fail)
        self.assertNotIn({'kind': 'removal_verified_name_absent_open_inode_unlinked'}, events)


class MockedMainTests(unittest.TestCase):
    def run_main(self, approved=False, fail_child=None, unlink_error=False, sink_alias=False, attached=False):
        parent = '/private/tmp/portstride-m13-parent-TEST'
        name = 'portstride-m13-' + 'a' * 32
        root = parent + '/' + name
        path_map = {parent: 10, name: 11, 'manifest.jsonl': 12, 'image.dmg': 13, '/private/tmp/evidence': 14}
        stats = {
            1: SimpleNamespace(st_dev=1, st_ino=99, st_uid=501, st_nlink=1, st_mode=0o100600),
            10: SimpleNamespace(st_dev=1, st_ino=10, st_uid=501, st_nlink=1, st_mode=0o40700),
            11: SimpleNamespace(st_dev=1, st_ino=11, st_uid=501, st_nlink=1, st_mode=0o40700),
            12: SimpleNamespace(st_dev=1, st_ino=12, st_uid=501, st_nlink=1, st_mode=0o100600),
            13: SimpleNamespace(st_dev=1, st_ino=13, st_uid=501, st_nlink=1, st_mode=0o100600, st_size=remove.EXPECTED_SIZE),
            14: SimpleNamespace(st_dev=1, st_ino=14, st_uid=501, st_nlink=1, st_mode=0o100600),
        }
        manifest = [{'run': name, 'state': 'prepared', 'parent': [1,10], 'root': [1,11], 'manifest': [1,12]},
                    {'state': 'command_returned', 'exit_code': 0},
                    {'state': 'created', 'identity': [1,13], 'size': remove.EXPECTED_SIZE},
                    {'state': 'attach_started'},
                    {'state': 'attachment_preliminary', 'mount': root + '/mounts/PortstrideM13'}]
        if sink_alias:
            stats[1].st_ino = 13
        calls, events = [], []
        def fake_open(path, flags, **kwargs):
            return path_map[path]
        def fake_fstat(fd):
            return stats[fd]
        def fake_stat(path, **kwargs):
            if path == parent:
                return stats[10]
            if path == 'image.dmg' and calls:
                raise FileNotFoundError()
            raise AssertionError(path)
        def bound(parent_fd, child, flags, identity):
            if child == fail_child:
                raise ValueError('identity changed')
            return 88
        def unlink(path, **kwargs):
            calls.append(path)
            if unlink_error:
                raise OSError('ambiguous unlink')
            stats[13].st_nlink = 0
        argv = ['script', root, '/private/tmp/evidence', '--manifest-sha256', 'a'*64,
                '--detach-evidence-sha256', 'b'*64] + (['--approved-remove'] if approved else [])
        with patch.object(remove.argparse, '_', side_effect=lambda message: message), \
             patch.object(sys, 'argv', argv), patch.object(sys, 'stderr', new_callable=io.StringIO), \
             patch.object(remove.os, 'open', side_effect=fake_open), patch.object(remove.os, 'close'), \
             patch.object(remove.os, 'fstat', side_effect=fake_fstat), patch.object(remove.os, 'stat', side_effect=fake_stat), \
             patch.object(remove.os, 'unlink', side_effect=unlink), patch.object(remove.os, 'geteuid', return_value=501), \
             patch.object(remove, 'read_private', side_effect=lambda fd, digest: manifest if fd == 12 else []), \
             patch.object(remove, 'verify_detach_evidence', return_value=(root + '/mounts/PortstrideM13', ('disk4',))), \
             patch.object(remove.detach, 'validate_evidence_sink'), patch.object(remove.detach, 'open_bound', side_effect=bound), \
             patch.object(remove.detach, 'command', return_value=b'mock'), patch.object(remove.detach, 'parse_mounts', return_value=[]), \
             patch.object(remove.plistlib, 'loads', return_value={}), \
             patch.object(remove, 'check_absence', side_effect=ValueError('attached') if attached else None), \
             patch.object(remove.detach, 'emit', side_effect=events.append):
            try:
                remove.main()
                result = 0
            except SystemExit as exc:
                result = exc.code
        return result, calls, events

    def test_full_main_preflight_never_unlinks(self):
        result, calls, events = self.run_main()
        self.assertEqual(result, 0)
        self.assertEqual(calls, [])
        self.assertEqual(events, [{'kind': 'removal_preflight_passed'}])

    def test_full_main_replaced_image_never_unlinks(self):
        result, calls, events = self.run_main(approved=True, fail_child='image.dmg')
        self.assertEqual(result, 1)
        self.assertEqual(calls, [])
        self.assertFalse(any(x.get('kind') == 'removal_started' for x in events))


class DetachEvidenceTests(unittest.TestCase):
    run_main = MockedMainTests.run_main

    def records(self):
        root = '/fixture'
        commands = [
            ['/usr/bin/hdiutil', 'info', '-plist'], ['/usr/sbin/diskutil', 'list', '-plist'],
            ['/usr/sbin/diskutil', 'apfs', 'list', '-plist'], ['/sbin/mount'],
        ]
        record = lambda cmd: {'kind': 'command', 'argv': cmd, 'exit_code': 0,
                              'stdout_base64': base64.b64encode(b'mock').decode()}
        preflight = [record(cmd) for cmd in commands]
        passed = {'kind':'preflight_passed','evidence': {'image':root+'/image.dmg',
                  'mount':root+'/mounts/PortstrideM13','devices':['disk4']}}
        operation = record(['/usr/bin/hdiutil','detach',root+'/mounts/PortstrideM13'])
        postflight = [record(cmd) for cmd in [commands[0], commands[3], commands[1], commands[2]]]
        return [{'kind': 'prerequisites_checked', 'recovery': False}] + preflight + [passed] + preflight.copy() + [operation] + postflight + [{'kind':'detach_verified'}]

    def test_complete_evidence_runs_two_topology_and_one_absence_checks(self):
        with patch.object(remove.plistlib, 'loads', return_value={}), \
             patch.object(remove.detach, 'parse_mounts', return_value=[]), \
             patch.object(remove.detach, 'validate_topology', return_value=('disk4',)) as topology, \
             patch.object(remove, 'check_absence') as absence:
            mount, devices = remove.verify_detach_evidence(self.records(), '/fixture')
        self.assertEqual(mount, '/fixture/mounts/PortstrideM13')
        self.assertEqual(devices, ('disk4',))
        self.assertEqual(topology.call_count, 2)
        self.assertEqual(absence.call_count, 1)

    def test_invalid_detach_or_postcheck_record_is_rejected(self):
        for index in (10, 11, 12, 13, 14):
            records = self.records()
            records[index] = dict(records[index], exit_code=1)
            with self.assertRaises(ValueError):
                remove.verify_detach_evidence(records, '/fixture')

    def test_recovery_detach_does_not_authorize_removal(self):
        for first in ({'kind': 'prerequisites_checked', 'recovery': True}, {'kind': 'prerequisites_checked'}):
            records = [first] + self.records()[1:]
            with self.assertRaisesRegex(ValueError, 'recovery'):
                remove.verify_detach_evidence(records, '/fixture')

    def test_wrong_run_or_missing_verified_outcome_is_rejected(self):
        records = self.records()
        with self.assertRaises(ValueError):
            remove.verify_detach_evidence(records, '/other')
        records[-1] = {'kind': 'stopped_or_uncertain'}
        with self.assertRaises(ValueError):
            remove.verify_detach_evidence(records, '/fixture')

    def test_full_main_approved_unlinks_only_once(self):
        result, calls, events = self.run_main(approved=True)
        self.assertEqual(result, 0)
        self.assertEqual(calls, ['image.dmg'])
        self.assertEqual(events[-1]['kind'], 'removal_verified_name_absent_open_inode_unlinked')

    def test_full_main_ambiguous_unlink_is_not_retried(self):
        result, calls, events = self.run_main(approved=True, unlink_error=True)
        self.assertEqual(result, 1)
        self.assertEqual(calls, ['image.dmg'])
        self.assertEqual(events[-1]['kind'], 'removal_stopped_or_uncertain')

    def test_full_main_protected_sink_never_emits_or_unlinks(self):
        result, calls, events = self.run_main(approved=True, sink_alias=True)
        self.assertEqual(result, 1)
        self.assertEqual(calls, [])
        self.assertEqual(events, [])

    def test_full_main_attachment_evidence_failure_prevents_unlink(self):
        result, calls, events = self.run_main(approved=True, attached=True)
        self.assertEqual(result, 1)
        self.assertEqual(calls, [])
        self.assertFalse(any(x.get('kind') == 'removal_started' for x in events))


if __name__ == "__main__":
    unittest.main()
