import hashlib
import os
import tempfile
import unittest
from unittest import mock

import m13_evidence as evidence


class EvidenceTests(unittest.TestCase):
    def test_new_run_and_exact_snapshot(self):
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            root = evidence.new_run(parent, 'run-' + 'a' * 32)
            source = os.path.join(parent, 'source')
            with open(source, 'wb') as f:
                f.write(b'evidence')
            digest = hashlib.sha256(b'evidence').hexdigest()
            result = evidence.snapshot(root, source, 'manifest-001.jsonl', digest)
            self.assertEqual(result, digest)
            self.assertTrue(os.path.isfile(os.path.join(root, 'manifest-001.jsonl.complete')))
            with open(os.path.join(root, 'manifest-001.jsonl'), 'rb') as f:
                self.assertEqual(f.read(), b'evidence')
            with self.assertRaises(FileExistsError):
                evidence.snapshot(root, source, 'manifest-001.jsonl', digest)

    def test_rejects_mismatch_and_symlink_without_destination(self):
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            root = evidence.new_run(parent, 'run-' + 'b' * 32)
            source = os.path.join(parent, 'source')
            with open(source, 'wb') as f:
                f.write(b'bytes')
            with self.assertRaises(ValueError):
                evidence.snapshot(root, source, 'manifest-001.jsonl', '0' * 64)
            self.assertEqual(os.listdir(root), [])
            link = os.path.join(parent, 'link')
            os.symlink(source, link)
            with self.assertRaises(OSError):
                evidence.snapshot(root, link, 'manifest-001.jsonl', '0' * 64)
            self.assertEqual(os.listdir(root), [])

    def test_invalid_names_and_untrusted_directory_fail_closed(self):
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            for invalid in ('../escape', 'run-short', 'run-' + 'a' * 32 + '/x'):
                with self.assertRaises(ValueError):
                    evidence.new_run(parent, invalid)
            os.chmod(parent, 0o755)
            with self.assertRaises(ValueError):
                evidence.new_run(parent, 'run-' + 'a' * 32)

    def test_mutation_between_digest_and_copy_leaves_uncertain_snapshot(self):
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            root = evidence.new_run(parent, 'run-' + 'c' * 32)
            source = os.path.join(parent, 'source')
            with open(source, 'wb') as f:
                f.write(b'bytes')
            digest = hashlib.sha256(b'bytes').hexdigest()
            with mock.patch.object(evidence, 'copy_stream', side_effect=OSError('injected')):
                with self.assertRaises(OSError):
                    evidence.snapshot(root, source, 'review-001.json', digest)
            self.assertTrue(os.path.isfile(os.path.join(root, 'review-001.json')))

class EvidenceReadbackTests(unittest.TestCase):
    def test_growth_is_bounded_and_cannot_produce_completion(self):
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            root = evidence.new_run(parent, 'run-' + 'd' * 32)
            source = os.path.join(parent, 'source')
            with open(source, 'wb') as f: f.write(b'12345')
            with mock.patch.object(evidence, 'MAX_BYTES', 4):
                with self.assertRaises(ValueError):
                    evidence.snapshot(root, source, 'manifest-001.jsonl', '0' * 64)
            self.assertEqual(os.listdir(root), [])

    def test_corrupt_stored_bytes_do_not_get_completion(self):
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            root = evidence.new_run(parent, 'run-' + 'e' * 32)
            source = os.path.join(parent, 'source')
            with open(source, 'wb') as f: f.write(b'bytes')
            digest = hashlib.sha256(b'bytes').hexdigest()
            actual_copy = evidence.copy_stream
            def corrupt(src, dst):
                result = actual_copy(src, dst)
                os.lseek(dst, 0, os.SEEK_SET)
                os.write(dst, b'X')
                return result
            with mock.patch.object(evidence, 'copy_stream', side_effect=corrupt):
                with self.assertRaises(ValueError):
                    evidence.snapshot(root, source, 'manifest-001.jsonl', digest)
            self.assertFalse(os.path.exists(os.path.join(root, 'manifest-001.jsonl.complete')))

class EvidenceFailureTests(unittest.TestCase):
    def test_growth_during_hash_is_bounded(self):
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            root = evidence.new_run(parent, 'run-' + 'f' * 32)
            source = os.path.join(parent, 'source')
            with open(source, 'wb') as f: f.write(b'x')
            with mock.patch.object(evidence, 'MAX_BYTES', 4), mock.patch.object(evidence.os, 'read', side_effect=[b'1234', b'5']):
                with self.assertRaises(ValueError):
                    evidence.snapshot(root, source, 'manifest-001.jsonl', '0' * 64)
            self.assertEqual(os.listdir(root), [])

    def test_marker_fsync_failure_is_not_a_successful_operation(self):
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            root = evidence.new_run(parent, 'run-' + '1' * 32)
            source = os.path.join(parent, 'source')
            with open(source, 'wb') as f: f.write(b'x')
            actual = evidence.os.fsync
            calls = 0
            def fail_second(fd):
                nonlocal calls
                calls += 1
                if calls == 2: raise OSError('marker sync failure')
                return actual(fd)
            with mock.patch.object(evidence.os, 'fsync', side_effect=fail_second):
                with self.assertRaises(OSError):
                    evidence.snapshot(root, source, 'manifest-001.jsonl', hashlib.sha256(b'x').hexdigest())
            self.assertTrue(os.path.exists(os.path.join(root, 'manifest-001.jsonl.complete')))

class OperationRecordTests(unittest.TestCase):
    def test_raw_command_record_round_trips_success_and_failure(self):
        import base64
        import json
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            root = evidence.new_run(parent, 'run-' + '2' * 32)
            for number, code in enumerate((0, 1), 1):
                name = f'operation-{number:03}.json'
                evidence.store_command(root, name, ['/usr/bin/example'], code, b'out\x00', b'err\xff')
                with open(os.path.join(root, name), 'rb') as f:
                    record = json.load(f)
                self.assertEqual(record['exit_code'], code)
                self.assertEqual(base64.b64decode(record['stdout_base64']), b'out\x00')
                self.assertEqual(base64.b64decode(record['stderr_base64']), b'err\xff')
                self.assertTrue(os.path.exists(os.path.join(root, name + '.complete')))

    def test_command_record_sync_failure_propagates(self):
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            root = evidence.new_run(parent, 'run-' + '3' * 32)
            with mock.patch.object(evidence.os, 'fsync', side_effect=OSError('sync failed')):
                with self.assertRaises(OSError):
                    evidence.store_command(root, 'operation-001.json', ['/usr/bin/example'], 1, b'out', b'err')
