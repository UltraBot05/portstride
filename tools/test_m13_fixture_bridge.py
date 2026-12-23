import subprocess
import unittest
import os
import io
import json
from contextlib import ExitStack
import sys
from unittest import mock
import m13_fixture_bridge as bridge


class BridgeTests(unittest.TestCase):
    def test_untracked_source_files_fail_the_revision_check(self):
        revision = 'a' * 40
        for listing, accepted in ((b'', True), (b'?? tools/json.py\n', False)):
            def run(argv, **kwargs):
                out = revision.encode() if 'rev-parse' in argv else listing if 'status' in argv else b''
                return subprocess.CompletedProcess(argv, 0, out, b'')
            with mock.patch.object(bridge.subprocess, 'run', side_effect=run):
                if accepted:
                    bridge.verify_revision(revision)
                else:
                    with self.assertRaises(ValueError):
                        bridge.verify_revision(revision)

    def test_bridge_prerequisites_reject_missing_archived_attachment(self):
        with mock.patch.object(bridge.attach, 'archive_path', return_value='/missing'):
            with self.assertRaises((FileNotFoundError, ValueError)):
                bridge.require_prerequisites('/run', [{'state': 'prepared'}] * 5, 'first')

    def test_recorded_command_archival_failure_blocks_result(self):
        result = bridge.subprocess.CompletedProcess([], 0, b'raw', b'err')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result), mock.patch.object(bridge.evidence, 'store_command', side_effect=OSError('archive failed')):
            with self.assertRaises(OSError):
                bridge.Archive('/run', 100).command(['/usr/bin/hdiutil', 'info', '-plist'])

    def test_prerequisite_attachment_archive_binds_exact_manifest(self):
        import tempfile
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            root = os.path.join(parent, 'run')
            archive = os.path.join(parent, 'archive')
            os.mkdir(root, 0o700)
            os.mkdir(archive, 0o700)
            records = [{'state': 'prepared'}, {'state': 'command_returned', 'exit_code': 0}, {'state': 'created'},
                       {'state': 'attach_started'}, {'state': 'attachment_preliminary'}]
            raw = b''.join((json.dumps(x) + '\n').encode() for x in records)
            with open(os.path.join(root, 'manifest.jsonl'), 'wb') as f: f.write(raw)
            with open(os.path.join(archive, 'manifest-005.jsonl'), 'wb') as f: f.write(raw)
            with open(os.path.join(archive, 'manifest-003.jsonl'), 'wb') as f: f.write(b''.join((json.dumps(x) + '\n').encode() for x in records[:3]))
            argv = [['/usr/bin/hdiutil', 'info', '-plist'], ['/usr/bin/hdiutil', 'attach', '-plist', '-nobrowse', '-noautoopen', '-mountroot', root + '/mounts', root + '/image.dmg'], ['/usr/bin/hdiutil', 'info', '-plist'], ['/sbin/mount']]
            for number, command in enumerate(argv, 4):
                with open(os.path.join(archive, f'operation-{number:03}.json'), 'w') as f:
                    json.dump({'argv': command, 'exit_code': 0}, f)
            with mock.patch.object(bridge.attach, 'archive_path', return_value=archive), mock.patch.object(bridge.attach, 'require_creation_checkpoint'), mock.patch.object(bridge.evidence, 'checkpoint'):
                self.assertEqual(bridge.require_prerequisites(root, records, 'first'), archive)
                with open(os.path.join(archive, 'operation-005.json'), 'w') as f: json.dump({'argv': argv[1], 'exit_code': 1}, f)
                with self.assertRaises(ValueError): bridge.require_prerequisites(root, records, 'first')
                with open(os.path.join(archive, 'operation-005.json'), 'w') as f: json.dump({'argv': argv[1], 'exit_code': 0}, f)
                with open(os.path.join(archive, 'manifest-005.jsonl'), 'wb') as f: f.write(b'wrong')
                with self.assertRaises(ValueError): bridge.require_prerequisites(root, records, 'first')

    def test_archive_command_preserves_nonzero_output_and_refuses_failed_archive(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            os.chmod(root, 0o700)
            result = bridge.subprocess.CompletedProcess([], 7, b'partial', b'error')
            with mock.patch.object(bridge.subprocess, 'run', return_value=result):
                self.assertEqual(bridge.Archive(root, 100).command(['/usr/bin/example']).returncode, 7)
            with open(os.path.join(root, 'operation-100.json')) as f:
                event = json.load(f)
            self.assertEqual(event['exit_code'], 7)
            self.assertEqual(bridge.base64.b64decode(event['stdout_base64']), b'partial')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result), mock.patch.object(bridge.evidence, 'store_command', side_effect=OSError('sync failed')):
            with self.assertRaises(OSError):
                bridge.Archive('/unused', 100).command(['/usr/bin/example'])

    def test_manifest_snapshot_failure_blocks_completion(self):
        with mock.patch.object(bridge.evidence, 'snapshot', side_effect=OSError('readback failed')):
            with self.assertRaises(OSError):
                bridge.Archive('/unused', 100).snapshot_manifest('/unused/manifest.jsonl')

    def test_manifest_case_mode_rejects_unknown_and_preserves_legacy(self):
        self.assertEqual(bridge.expected_case_from_manifest({'state': 'prepared'}), 0)
        self.assertEqual(bridge.expected_case_from_manifest({'requested_filesystem': 'apfs'}), 0)
        self.assertEqual(bridge.expected_case_from_manifest({'requested_filesystem': 'case-sensitive-apfs'}), 1)
        for invalid in (None, '', 'unknown', 1, True):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                bridge.expected_case_from_manifest({'requested_filesystem': invalid})

    def test_selected_filesystem_must_match_manifest(self):
        self.assertEqual(bridge.require_filesystem({'requested_filesystem': 'case-sensitive-apfs'}, 'case-sensitive-apfs'), 1)
        self.assertEqual(bridge.require_filesystem({}, 'apfs'), 0)
        with self.assertRaises(ValueError):
            bridge.require_filesystem({'requested_filesystem': 'case-sensitive-apfs'}, 'apfs')
        with self.assertRaises(ValueError):
            bridge.require_filesystem({}, 'case-sensitive-apfs')

    def test_case_probe_requires_exact_known_observation(self):
        for expected in (0, 1):
            with self.subTest(expected=expected), mock.patch.object(bridge.os, 'fpathconf', return_value=expected):
                bridge.verify_case_behavior(11, expected)
            for observed in (-1, 1 - expected, None, True):
                with self.subTest(expected=expected, observed=observed), mock.patch.object(bridge.os, 'fpathconf', return_value=observed):
                    with self.assertRaises(ValueError):
                        bridge.verify_case_behavior(11, expected)
        with mock.patch.object(bridge.os, 'fpathconf', side_effect=OSError('unavailable')):
            with self.assertRaises(ValueError):
                bridge.verify_case_behavior(11, 1)

    def test_case_sensitive_mount_requires_case_sensitive_probe(self):
        with mock.patch.object(bridge, 'ident', side_effect=[[1, 2], [3, 4]]), mock.patch.object(bridge.os, 'stat', side_effect=[mock.Mock(st_dev=1, st_ino=2), mock.Mock(st_dev=3, st_ino=4)]), mock.patch.object(bridge.subprocess, 'run') as run, mock.patch.object(bridge.os, 'fpathconf', return_value=0):
            info = {'images': [{'image-path': '/run/image.dmg', 'system-entities': [{'dev-entry': '/dev/disk1', 'mount-point': '/run/mounts/PortstrideM13'}]}]}
            run.side_effect = [mock.Mock(returncode=0, stdout=bridge.plistlib.dumps(info)), mock.Mock(returncode=0, stdout=b'/dev/disk1 on /run/mounts/PortstrideM13 (apfs, local)\n')]
            with self.assertRaisesRegex(ValueError, 'case behavior'):
                bridge.verify_run('/run', 11, 12, [1, 2], [3, 4], expected_case=1)

    def test_verify_run_checks_both_modes_and_unavailable_probe(self):
        mount = '/run/mounts/PortstrideM13'
        entities = [{'dev-entry': '/dev/disk42', 'mount-point': mount}]
        info = bridge.plistlib.dumps({'images': [{'image-path': '/run/image.dmg', 'system-entities': entities}]})
        for expected, observed, succeeds in [(0, 0, True), (1, 1, True), (0, 1, False), (1, -1, False)]:
            results = [bridge.subprocess.CompletedProcess([], 0, info, b''), bridge.subprocess.CompletedProcess([], 0, ('/dev/disk42 on ' + mount + ' (apfs, local)\n').encode(), b'')]
            with self.subTest(expected=expected, observed=observed), mock.patch.object(bridge, 'ident', side_effect=[[1, 2], [3, 4]]), mock.patch.object(bridge.os, 'stat', side_effect=[mock.Mock(st_dev=1, st_ino=2), mock.Mock(st_dev=3, st_ino=4)]), mock.patch.object(bridge.subprocess, 'run', side_effect=results), mock.patch.object(bridge.os, 'fpathconf', return_value=observed):
                if succeeds:
                    bridge.verify_run('/run', 11, 12, [1, 2], [3, 4], expected)
                else:
                    with self.assertRaises(ValueError):
                        bridge.verify_run('/run', 11, 12, [1, 2], [3, 4], expected)

    def test_case_sensitive_run_checks_probe_before_fixture_mutation(self):
        root = '/private/tmp/portstride-m13-parent-test/portstride-m13-test'
        binary = bridge.REPO + '/target/debug/deps/portstride_platform_macos-test'
        records = [{'state': 'prepared', 'run': 'portstride-m13-test', 'requested_filesystem': 'case-sensitive-apfs', 'parent': [1, 1], 'root': [1, 2], 'manifest': [1, 3]}, {'state': 'command_returned', 'exit_code': 0}, {'state': 'created', 'identity': [1, 4]}, {'state': 'attach_started', 'mount_root': [1, 5]}, {'state': 'attachment_preliminary', 'mount': root + '/mounts/PortstrideM13'}]
        stat_result = mock.Mock(st_mode=0o100700, st_uid=501, st_nlink=1, st_dev=1, st_ino=1)
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(bridge.os, 'open', side_effect=[10, 11, 12, 13, 14, 15, 16]))
            stack.enter_context(mock.patch.object(bridge.os, 'close'))
            stack.enter_context(mock.patch.object(bridge.os, 'dup', return_value=17))
            stack.enter_context(mock.patch.object(bridge.os, 'fdopen', return_value=io.StringIO(''.join(json.dumps(r) + '\n' for r in records))))
            stack.enter_context(mock.patch.object(bridge.os, 'fstat', return_value=stat_result))
            stack.enter_context(mock.patch.object(bridge.os, 'geteuid', return_value=501))
            stack.enter_context(mock.patch.object(bridge.os, 'stat', return_value=stat_result))
            stack.enter_context(mock.patch.object(bridge, 'ident', return_value=[1, 1]))
            stack.enter_context(mock.patch.object(bridge, 'bound'))
            stack.enter_context(mock.patch.object(bridge, 'require_digest'))
            stack.enter_context(mock.patch.object(bridge, 'require_prerequisites', return_value='/archive'))
            stack.enter_context(mock.patch.object(bridge.Archive, 'command', return_value=mock.Mock(returncode=0, stdout=b'', stderr=b'')))
            stack.enter_context(mock.patch.object(bridge, 'verify_revision'))
            probe = stack.enter_context(mock.patch.object(bridge, 'verify_run', side_effect=ValueError('case behavior unavailable or changed')))
            mkdir = stack.enter_context(mock.patch.object(bridge.os, 'mkdir'))
            write = stack.enter_context(mock.patch.object(bridge, 'write_all'))
            with self.assertRaisesRegex(ValueError, 'case behavior'):
                bridge.run(root, binary, True, 'a' * 64, 'b' * 40, filesystem='case-sensitive-apfs')
            self.assertEqual(probe.call_args.args[-2], 1)
            mkdir.assert_not_called()
            write.assert_not_called()

    def test_run_refuses_pre_mutation_archive_failure(self):
        root = '/private/tmp/portstride-m13-parent-test/portstride-m13-test'
        binary = bridge.REPO + '/target/debug/deps/portstride_platform_macos-test'
        records = [{'state': 'prepared', 'run': 'portstride-m13-test', 'requested_filesystem': 'case-sensitive-apfs', 'parent': [1, 1], 'root': [1, 2], 'manifest': [1, 3]}, {'state': 'command_returned', 'exit_code': 0}, {'state': 'created', 'identity': [1, 4]}, {'state': 'attach_started', 'mount_root': [1, 5]}, {'state': 'attachment_preliminary', 'mount': root + '/mounts/PortstrideM13'}]
        stat_result = mock.Mock(st_mode=0o100700, st_uid=501, st_nlink=1, st_dev=1, st_ino=1)
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(bridge.os, 'open', side_effect=[10, 11, 12, 13, 14, 15, 16]))
            stack.enter_context(mock.patch.object(bridge.os, 'close'))
            stack.enter_context(mock.patch.object(bridge.os, 'dup', return_value=17))
            stack.enter_context(mock.patch.object(bridge.os, 'fdopen', return_value=io.StringIO(''.join(json.dumps(r) + '\n' for r in records))))
            stack.enter_context(mock.patch.object(bridge.os, 'fstat', return_value=stat_result))
            stack.enter_context(mock.patch.object(bridge.os, 'geteuid', return_value=501))
            stack.enter_context(mock.patch.object(bridge.os, 'stat', return_value=stat_result))
            stack.enter_context(mock.patch.object(bridge, 'ident', return_value=[1, 1]))
            stack.enter_context(mock.patch.object(bridge, 'bound'))
            stack.enter_context(mock.patch.object(bridge, 'require_digest'))
            stack.enter_context(mock.patch.object(bridge, 'require_prerequisites', return_value='/archive'))
            stack.enter_context(mock.patch.object(bridge.Archive, 'command', side_effect=OSError('archive failed')))
            stack.enter_context(mock.patch.object(bridge, 'verify_revision'))
            probe = stack.enter_context(mock.patch.object(bridge, 'verify_run'))
            mkdir = stack.enter_context(mock.patch.object(bridge.os, 'mkdir'))
            write = stack.enter_context(mock.patch.object(bridge, 'write_all'))
            with self.assertRaisesRegex(OSError, 'archive failed'):
                bridge.run(root, binary, True, 'a' * 64, 'b' * 40, filesystem='case-sensitive-apfs')
            probe.assert_called_once()
            mkdir.assert_not_called()
            write.assert_not_called()

    def test_metadata_cannot_use_benchmark_approval(self):
        args = ['bridge', '/run', '/binary', '--batch', 'metadata', '--execute-approved-benchmark-fixture-writes', '--reviewed-sha256', 'a' * 64, '--reviewed-revision', 'b' * 40]
        with mock.patch.object(sys, 'argv', args), mock.patch.object(bridge, 'run') as run:
            bridge.main()
        self.assertFalse(run.call_args.args[2])

    def test_metadata_is_exact_ignored_and_nocapture(self):
        result = bridge.subprocess.CompletedProcess([], 0, b'test result: ok. 1 passed; 0 failed', b'')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result) as execute:
            bridge.run_test('/binary', '/tmp/fixture', bridge.METADATA_TESTS[0])
        self.assertEqual(execute.call_args.args[0], ['/binary', bridge.METADATA_TESTS[0], '--exact', '--test-threads=1', '--ignored', '--nocapture'])

    def test_metadata_prior_requires_pinned_completed_benchmark(self):
        records = [{'state': 'prepared'}] * 5
        records += [{'state': 'fixture_setup_started', 'binary_sha256': bridge.PRIOR_DIGEST, 'source_revision': bridge.PRIOR_REVISION, 'mount': [7, 2]}, {'state': 'fixture_parent_created', 'name': 'portstride-test-parent-' + 'c' * 32, 'identity': [7, 16]}]
        for name in bridge.TESTS:
            records.extend([{'state': 'test_started', 'test': name}, {'state': 'test_passed', 'test': name}])
        records += [{'state': 'fixture_setup_started', 'batch': 'next', 'binary_sha256': bridge.PRIOR_DIGEST, 'source_revision': bridge.PRIOR_REVISION, 'mount': [7, 2]}, {'state': 'fixture_parent_created', 'name': 'portstride-test-parent-' + 'd' * 32, 'identity': [7, 17]}]
        for name in bridge.NEXT_TESTS:
            records.extend([{'state': 'test_started', 'test': name}, {'state': 'test_passed', 'test': name}])
        records += [{'state': 'fixture_setup_started', 'batch': 'benchmark', 'binary_sha256': 'a' * 64, 'source_revision': 'b' * 40, 'mount': [7, 2]}, {'state': 'fixture_parent_created', 'name': 'portstride-test-parent-' + 'e' * 32, 'identity': [7, 18]}, {'state': 'test_started', 'test': bridge.BENCHMARK_TESTS[0]}, {'state': 'test_finished_pending_verification', 'test': bridge.BENCHMARK_TESTS[0], 'exit_code': 0, 'stdout': 'timings', 'stderr': ''}, {'state': 'test_passed', 'test': bridge.BENCHMARK_TESTS[0]}]
        self.assertEqual(len(bridge.validate_metadata_prior(records, [7, 2], 'a' * 64, 'b' * 40)), 3)
        for broken in (records[:-1], records + [{'state': 'unexpected'}]):
            with self.assertRaises(ValueError):
                bridge.validate_metadata_prior(broken, [7, 2], 'a' * 64, 'b' * 40)
        with self.assertRaises(ValueError):
            bridge.validate_metadata_prior(records, [7, 2], 'f' * 64, 'b' * 40)
        with self.assertRaises(ValueError):
            bridge.validate_metadata_prior(records, [7, 2], 'a' * 64, 'b' * 40, 'c' * 64, 'd' * 40)
        self.assertEqual(len(bridge.validate_metadata_prior(records, [7, 2], 'a' * 64, 'b' * 40, bridge.PRIOR_DIGEST, bridge.PRIOR_REVISION)), 3)

    def test_benchmark_output_recorded_before_postcheck_and_no_pass_on_identity_failure(self):
        result = bridge.subprocess.CompletedProcess([], 0, b'raw timing', b'fixture output')
        events = []
        def record(event):
            events.append(event['state'])
        def changed():
            self.assertEqual(events, ['test_finished_pending_verification'])
            raise ValueError('identity changed')
        with self.assertRaises(ValueError):
            bridge.finish_benchmark(bridge.BENCHMARK_TESTS[0], result, record, changed)
        self.assertEqual(events, ['test_finished_pending_verification'])

    def test_benchmark_pass_follows_postcheck(self):
        result = bridge.subprocess.CompletedProcess([], 0, b'raw timing', b'fixture output')
        events = []
        def record(event):
            events.append(event)
        def check():
            self.assertEqual(events[0]['stdout'], 'raw timing')
            self.assertEqual(events[0]['exit_code'], 0)
            self.assertEqual(len(events), 1)
        bridge.finish_benchmark(bridge.BENCHMARK_TESTS[0], result, record, check)
        self.assertEqual([event['state'] for event in events], ['test_finished_pending_verification', 'test_passed'])

    def test_benchmark_cannot_use_next_batch_approval(self):
        args = ['bridge', '/run', '/binary', '--batch', 'benchmark', '--execute-approved-next-fixture-writes', '--reviewed-sha256', 'a' * 64, '--reviewed-revision', 'b' * 40]
        with mock.patch.object(sys, 'argv', args), mock.patch.object(bridge, 'run') as run:
            bridge.main()
        self.assertFalse(run.call_args.args[2])

    def test_benchmark_runs_only_with_ignored_flag(self):
        result = bridge.subprocess.CompletedProcess([], 0, b'test result: ok. 1 passed; 0 failed', b'')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result) as execute:
            bridge.run_test('/binary', '/tmp/fixture', bridge.BENCHMARK_TESTS[0])
        self.assertEqual(execute.call_args.args[0], ['/binary', bridge.BENCHMARK_TESTS[0], '--exact', '--test-threads=1', '--ignored', '--nocapture'])

    def test_benchmark_prior_accepts_new_run_pins_and_first_batch_marker(self):
        digest, revision = 'a' * 64, 'b' * 40
        records = [{'state': 'prepared'}] * 5
        records += [{'state': 'fixture_setup_started', 'batch': 'first', 'binary_sha256': digest, 'source_revision': revision, 'mount': [7, 2]}, {'state': 'fixture_parent_created', 'name': 'portstride-test-parent-' + 'c' * 32, 'identity': [7, 16]}]
        for name in bridge.TESTS:
            records.extend([{'state': 'test_started', 'test': name}, {'state': 'test_passed', 'test': name}])
        records += [{'state': 'fixture_setup_started', 'batch': 'next', 'binary_sha256': digest, 'source_revision': revision, 'mount': [7, 2]}, {'state': 'fixture_parent_created', 'name': 'portstride-test-parent-' + 'd' * 32, 'identity': [7, 17]}]
        for name in bridge.NEXT_TESTS:
            records.extend([{'state': 'test_started', 'test': name}, {'state': 'test_passed', 'test': name}])
        self.assertEqual(len(bridge.validate_benchmark_prior(records, [7, 2], digest, revision)), 2)
        with self.assertRaises(ValueError):
            bridge.validate_benchmark_prior(records, [7, 2], 'c' * 64, revision)

    def test_benchmark_requires_complete_ordered_next_batch(self):
        records = [{'state': 'prepared'}] * 5
        records += [{'state': 'fixture_setup_started', 'binary_sha256': bridge.PRIOR_DIGEST, 'source_revision': bridge.PRIOR_REVISION, 'mount': [7, 2]}, {'state': 'fixture_parent_created', 'name': 'portstride-test-parent-' + 'c' * 32, 'identity': [7, 16]}]
        for name in bridge.TESTS:
            records.extend([{'state': 'test_started', 'test': name}, {'state': 'test_passed', 'test': name}])
        records += [{'state': 'fixture_setup_started', 'batch': 'next', 'binary_sha256': bridge.PRIOR_DIGEST, 'source_revision': bridge.PRIOR_REVISION, 'mount': [7, 2]}, {'state': 'fixture_parent_created', 'name': 'portstride-test-parent-' + 'd' * 32, 'identity': [7, 17]}]
        for name in bridge.NEXT_TESTS:
            records.extend([{'state': 'test_started', 'test': name}, {'state': 'test_passed', 'test': name}])
        self.assertEqual(len(bridge.validate_benchmark_prior(records, [7, 2])), 2)
        with self.assertRaises(ValueError):
            bridge.validate_benchmark_prior(records[:-1], [7, 2])
        records[-1]['test'] = 'unapproved'
        with self.assertRaises(ValueError):
            bridge.validate_benchmark_prior(records, [7, 2])

    def test_benchmark_resource_limits_fail_closed(self):
        sufficient = mock.Mock(f_bavail=3_000_000, f_frsize=4096)
        insufficient = mock.Mock(f_bavail=1, f_frsize=4096)
        with mock.patch.object(bridge.os, 'fstatvfs', side_effect=[sufficient, insufficient]):
            with self.assertRaises(ValueError):
                bridge.check_benchmark_space(1, 2)

    def test_requires_approval_before_any_setup(self):
        with mock.patch.object(bridge, 'verify_run') as verify:
            with self.assertRaises(PermissionError):
                bridge.run('/run', '/binary', False)
            verify.assert_not_called()

    def test_only_approved_exact_test_names(self):
        with mock.patch.object(bridge.subprocess, 'run') as execute:
            with self.assertRaises(ValueError):
                bridge.run_test('/binary', '/tmp/fixture', 'cleanup_fixture')
            execute.assert_not_called()

    def test_no_matching_test_is_failure(self):
        result = bridge.subprocess.CompletedProcess([], 0, b'test result: ok. 0 passed; 0 failed', b'')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result):
            with self.assertRaises(RuntimeError):
                bridge.run_test('/binary', '/tmp/fixture', bridge.TESTS[0])

    def test_test_is_exact_and_single_threaded(self):
        result = bridge.subprocess.CompletedProcess([], 0, b'test result: ok. 1 passed; 0 failed', b'')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result) as execute:
            bridge.run_test('/binary', '/tmp/fixture', bridge.TESTS[0])
        args, kwargs = execute.call_args
        self.assertEqual(args[0], ['/binary', bridge.TESTS[0], '--exact', '--test-threads=1'])
        self.assertEqual(kwargs['env']['TMPDIR'], '/tmp/fixture')

    def test_failed_test_stops(self):
        result = bridge.subprocess.CompletedProcess([], 1, b'test result: FAILED. 0 passed; 1 failed', b'')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result):
            with self.assertRaises(RuntimeError):
                bridge.run_test('/binary', '/tmp/fixture', bridge.TESTS[0])

    def test_verify_run_rejects_changed_image_before_commands(self):
        with mock.patch.object(bridge, 'ident', side_effect=[[1, 2]]), mock.patch.object(bridge.os, 'stat', return_value=mock.Mock(st_dev=1, st_ino=99)), mock.patch.object(bridge.subprocess, 'run') as run:
            with self.assertRaises(ValueError):
                bridge.verify_run('/run', 11, 12, [1, 2], [3, 4])
            run.assert_not_called()

    def test_verify_run_rejects_ambiguous_attachment(self):
        stats = [mock.Mock(st_dev=1, st_ino=2), mock.Mock(st_dev=3, st_ino=4)]
        output = bridge.plistlib.dumps({'images': [{'image-path': '/run/image.dmg'}, {'image-path': '/alias'}]})
        result = bridge.subprocess.CompletedProcess([], 0, output, b'')
        with mock.patch.object(bridge, 'ident', side_effect=[[1, 2], [3, 4]]), mock.patch.object(bridge.os, 'stat', side_effect=stats), mock.patch.object(bridge.subprocess, 'run', return_value=result):
            with self.assertRaises(ValueError):
                bridge.verify_run('/run', 11, 12, [1, 2], [3, 4])

    def test_verify_run_accepts_consistent_mock_evidence(self):
        stats = [mock.Mock(st_dev=1, st_ino=2), mock.Mock(st_dev=3, st_ino=4)]
        mount = '/run/mounts/PortstrideM13'
        entities = [{'dev-entry': '/dev/disk42', 'mount-point': mount}]
        info = bridge.plistlib.dumps({'images': [{'image-path': '/run/image.dmg', 'system-entities': entities}]})
        results = [bridge.subprocess.CompletedProcess([], 0, info, b''), bridge.subprocess.CompletedProcess([], 0, ('/dev/disk42 on ' + mount + ' (apfs, local)\n').encode(), b'')]
        with mock.patch.object(bridge, 'ident', side_effect=[[1, 2], [3, 4]]), mock.patch.object(bridge.os, 'stat', side_effect=stats), mock.patch.object(bridge.subprocess, 'run', side_effect=results), mock.patch.object(bridge.os, 'fpathconf', return_value=0):
            bridge.verify_run('/run', 11, 12, [1, 2], [3, 4])

    def test_rejects_changed_binary_digest(self):
        with mock.patch.object(bridge, 'digest_fd', return_value='b' * 64):
            with self.assertRaises(ValueError):
                bridge.require_digest(10, 'a' * 64)

    def test_rejects_missing_exact_test_name(self):
        output = (bridge.TESTS[0] + ': test\n').encode()
        result = bridge.subprocess.CompletedProcess([], 0, output, b'')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result):
            with self.assertRaises(ValueError):
                bridge.verify_test_names('/binary')

    def test_accepts_exact_names_from_listing(self):
        output = ''.join(name + ': test\n' for name in bridge.TESTS).encode()
        result = bridge.subprocess.CompletedProcess([], 0, output, b'')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result):
            bridge.verify_test_names('/binary')

    def test_rejects_wrong_source_revision(self):
        result = bridge.subprocess.CompletedProcess([], 0, b'b' * 40 + b'\n', b'')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result):
            with self.assertRaises(ValueError):
                bridge.verify_revision('a' * 40)

    def test_next_batch_requires_complete_prior_batch_and_same_pins(self):
        base = [{'state': 'prepared'}, {'state': 'command_returned', 'exit_code': 0}, {'state': 'created'}, {'state': 'attach_started'}, {'state': 'attachment_preliminary'}]
        prior = [{'state': 'fixture_setup_started', 'binary_sha256': 'a' * 64, 'source_revision': 'b' * 40, 'mount': [7, 2]}, {'state': 'fixture_parent_created', 'name': 'portstride-test-parent-' + 'c' * 32, 'identity': [7, 16]}]
        for name in bridge.TESTS:
            prior += [{'state': 'test_started', 'test': name}, {'state': 'test_passed', 'test': name}]
        with self.assertRaises(ValueError):
            bridge.validate_prior_batch(base + prior[:-1], 'a' * 64, 'b' * 40, [7, 2])
        with self.assertRaises(ValueError):
            bridge.validate_prior_batch(base + prior, 'd' * 64, 'b' * 40, [7, 2])
        bridge.validate_prior_batch(base + prior, 'a' * 64, 'b' * 40, [7, 2])

    def test_next_batch_rejects_unapproved_test(self):
        with mock.patch.object(bridge.subprocess, 'run') as execute:
            with self.assertRaises(ValueError):
                bridge.run_test('/binary', '/tmp/fixture', 'unapproved')
            execute.assert_not_called()

    def test_listing_requires_each_next_batch_name(self):
        output = ''.join(name + ': test\n' for name in bridge.NEXT_TESTS[:-1]).encode()
        result = bridge.subprocess.CompletedProcess([], 0, output, b'')
        with mock.patch.object(bridge.subprocess, 'run', return_value=result):
            with self.assertRaises(ValueError):
                bridge.verify_test_names('/binary', bridge.NEXT_TESTS)

    def test_prior_batch_rejects_changed_mount_and_test_order(self):
        records = [{'state': 'prepared'}, {'state': 'command_returned'}, {'state': 'created'}, {'state': 'attach_started'}, {'state': 'attachment_preliminary'}, {'state': 'fixture_setup_started', 'binary_sha256': 'a' * 64, 'source_revision': 'b' * 40, 'mount': [7, 2]}, {'state': 'fixture_parent_created', 'name': 'portstride-test-parent-' + 'c' * 32, 'identity': [7, 16]}]
        for name in bridge.TESTS:
            records.extend([{'state': 'test_started', 'test': name}, {'state': 'test_passed', 'test': name}])
        with self.assertRaises(ValueError):
            bridge.validate_prior_batch(records, 'a' * 64, 'b' * 40, [8, 2])
        records[7]['test'] = bridge.TESTS[1]
        with self.assertRaises(ValueError):
            bridge.validate_prior_batch(records, 'a' * 64, 'b' * 40, [7, 2])
