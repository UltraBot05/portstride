import unittest
import sys
from unittest import mock
import m13_fixture_bridge as bridge


class BridgeTests(unittest.TestCase):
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
