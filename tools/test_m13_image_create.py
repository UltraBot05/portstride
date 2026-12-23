import os
import tempfile
import unittest
from unittest import mock

import m13_image_create as image


class CreationTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(image, 'require_no_attachments')
        self.addCleanup(patcher.stop)
        self.no_attachments = patcher.start()
        archive = tempfile.TemporaryDirectory()
        self.addCleanup(archive.cleanup)
        os.chmod(archive.name, 0o700)
        evidence_root = mock.patch.object(image, 'EVIDENCE_ROOT', archive.name)
        self.addCleanup(evidence_root.stop)
        evidence_root.start()

    def test_creation_checks_for_other_attachments_before_creating_root(self):
        self.no_attachments.side_effect = ValueError('attachments exist')
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            with self.assertRaises(ValueError):
                image.create(parent, filesystem='case-sensitive-apfs')
            self.assertEqual(os.listdir(parent), [])

    def test_attachment_appearing_before_create_stops_utility(self):
        self.no_attachments.side_effect = [None, ValueError('attachment appeared')]
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            with mock.patch.object(image.subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    image.create(parent, filesystem='case-sensitive-apfs')
                run.assert_not_called()
            self.assertEqual(self.no_attachments.call_count, 2)

    def test_create_archives_raw_success_and_final_manifest(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            def fake_run(command, **kwargs):
                with open(command[-1], 'xb') as f: f.write(b'mocked image')
                return image.subprocess.CompletedProcess(command, 0, b'raw\x00output', b'notice\xff')
            with mock.patch.object(image.subprocess, 'run', side_effect=fake_run):
                root = image.create(parent, filesystem='case-sensitive-apfs')
            archive = os.path.join(image.EVIDENCE_ROOT, 'run-' + os.path.basename(root).removeprefix('portstride-m13-'))
            with open(os.path.join(archive, 'operation-003.json')) as f:
                record = image.json.load(f)
            self.assertEqual(image.evidence.base64.b64decode(record['stdout_base64']), b'raw\x00output')
            self.assertEqual(image.evidence.base64.b64decode(record['stderr_base64']), b'notice\xff')
            self.assertEqual(record['exit_code'], 0)
            self.assertTrue(os.path.exists(os.path.join(archive, 'manifest-003.jsonl.complete')))

    def test_create_refuses_when_preoperation_archive_fails(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            inventory = image.subprocess.CompletedProcess([], 0, image.plistlib.dumps({'images': []}), b'')
            with mock.patch.object(image.subprocess, 'run', return_value=inventory) as run, mock.patch.object(image.evidence, 'store_command', side_effect=OSError('archive failed')):
                with self.assertRaises(OSError): image.create(parent, filesystem='case-sensitive-apfs')
            self.assertEqual(run.call_count, 1)  # inventory only; no create command
            retained = os.listdir(parent)
            self.assertEqual(len(retained), 1)
            self.assertFalse(os.path.exists(os.path.join(parent, retained[0], 'image.dmg')))

    def test_nonzero_create_output_is_archived_before_failure(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            result = image.subprocess.CompletedProcess([], 7, b'partial', b'failed')
            with mock.patch.object(image.subprocess, 'run', return_value=result):
                with self.assertRaises(RuntimeError): image.create(parent)
            run = os.listdir(parent)[0]
            archive = os.path.join(image.EVIDENCE_ROOT, 'run-' + run.removeprefix('portstride-m13-'))
            with open(os.path.join(archive, 'operation-003.json')) as f: record = image.json.load(f)
            self.assertEqual(record['exit_code'], 7)
            self.assertEqual(image.evidence.base64.b64decode(record['stdout_base64']), b'partial')
            self.assertTrue(os.path.exists(os.path.join(archive, 'manifest-002.jsonl.complete')))

    def test_case_sensitive_apfs_is_selected_without_running_a_real_utility(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            def fake_run(command, **kwargs):
                self.assertEqual(command[command.index('-fs') + 1], 'Case-sensitive APFS')
                with open(command[-1], 'xb') as f:
                    f.write(b'mocked image')
                return image.subprocess.CompletedProcess(command, 0, b'', b'')
            with mock.patch.object(image.subprocess, 'run', side_effect=fake_run):
                root = image.create(parent, filesystem='case-sensitive-apfs')
            with open(os.path.join(root, 'manifest.jsonl')) as f:
                records = [image.json.loads(line) for line in f]
            self.assertEqual(records[0]['requested_filesystem'], 'case-sensitive-apfs')

    def test_rejects_unknown_filesystem_before_creating_run_or_invoking_utility(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            with mock.patch.object(image.subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    image.create(parent, filesystem='unknown')
                run.assert_not_called()
            self.assertEqual(os.listdir(parent), [])

    def test_rejects_nonprivate_parent_before_command(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            os.chmod(parent, 0o755)
            with mock.patch.object(image.subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    image.create(parent)
                run.assert_not_called()

    def test_rejects_low_space_before_command(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            with mock.patch.object(image.os, 'fstatvfs', return_value=mock.Mock(f_bavail=0, f_frsize=4096)), mock.patch.object(image.subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    image.create(parent)
                run.assert_not_called()

    def test_failed_command_retains_manifest_and_never_cleans(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            failure = image.subprocess.CompletedProcess([], 1, b'', b'failure')
            with mock.patch.object(image.subprocess, 'run', return_value=failure):
                with self.assertRaises(RuntimeError):
                    image.create(parent)
            runs = os.listdir(parent)
            self.assertEqual(len(runs), 1)
            self.assertIn('manifest.jsonl', os.listdir(os.path.join(parent, runs[0])))

    def test_success_records_image_identity(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            def fake_run(command, **kwargs):
                with open(command[-1], 'xb') as f:
                    f.write(b'mocked image')
                return image.subprocess.CompletedProcess(command, 0, b'', b'')
            with mock.patch.object(image.subprocess, 'run', side_effect=fake_run):
                root = image.create(parent)
            with open(os.path.join(root, 'manifest.jsonl')) as f:
                records = [image.json.loads(line) for line in f]
            self.assertEqual(records[-1]['state'], 'created')
            self.assertEqual(records[-1]['size'], len(b'mocked image'))
            image_stat = os.stat(os.path.join(root, 'image.dmg'))
            self.assertEqual(records[-1]['identity'], [image_stat.st_dev, image_stat.st_ino])

    def test_rejects_unrelated_parent(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as base:
            nested = os.path.join(base, 'personal')
            os.mkdir(nested, 0o700)
            with mock.patch.object(image.subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    image.create(nested)
                run.assert_not_called()

    def test_rejects_image_with_multiple_links(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            def fake_run(command, **kwargs):
                with open(command[-1], 'xb') as f:
                    f.write(b'mocked image')
                os.link(command[-1], command[-1] + '.alias')
                return image.subprocess.CompletedProcess(command, 0, b'', b'')
            with mock.patch.object(image.subprocess, 'run', side_effect=fake_run):
                with self.assertRaises(ValueError):
                    image.create(parent)

    def test_rejects_replaced_image(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            def fake_run(command, **kwargs):
                os.symlink('/dev/null', command[-1])
                return image.subprocess.CompletedProcess(command, 0, b'', b'')
            with mock.patch.object(image.subprocess, 'run', side_effect=fake_run):
                with self.assertRaises(OSError):
                    image.create(parent)

    def test_rejects_symlink_parent(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as other:
            link = other + '-link'
            os.symlink(other, link)
            try:
                with mock.patch.object(image.subprocess, 'run') as run:
                    with self.assertRaises(ValueError):
                        image.create(link)
                    run.assert_not_called()
            finally:
                os.unlink(link)

    def test_rejects_preexisting_image_before_command(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            original_stat = image.os.stat
            def fake_stat(path, *args, **kwargs):
                if path == 'image.dmg':
                    return mock.Mock()
                return original_stat(path, *args, **kwargs)
            with mock.patch.object(image.os, 'stat', side_effect=fake_stat), mock.patch.object(image.subprocess, 'run') as run:
                with self.assertRaisesRegex(ValueError, 'already exists'):
                    image.create(parent)
                run.assert_not_called()

    def test_rejects_replaced_run_directory_before_command(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            original_stat = image.os.stat
            def fake_stat(path, *args, **kwargs):
                result = original_stat(path, *args, **kwargs)
                if isinstance(path, str) and path.startswith(parent + '/portstride-m13-'):
                    return mock.Mock(st_dev=result.st_dev, st_ino=result.st_ino + 1)
                return result
            with mock.patch.object(image.os, 'stat', side_effect=fake_stat), mock.patch.object(image.subprocess, 'run') as run:
                with self.assertRaisesRegex(ValueError, 'binding changed'):
                    image.create(parent)
                run.assert_not_called()



class AttachmentGateTests(unittest.TestCase):
    def test_rejects_existing_missing_malformed_and_failed_info(self):
        cases = [image.subprocess.CompletedProcess([], 0, image.plistlib.dumps({'images': [{}]}), b''),
                 image.subprocess.CompletedProcess([], 0, image.plistlib.dumps({}), b''),
                 image.subprocess.CompletedProcess([], 0, b'bad', b''),
                 image.subprocess.CompletedProcess([], 1, b'', b'failed')]
        for result in cases:
            with self.subTest(result=result), mock.patch.object(image.subprocess, 'run', return_value=result), self.assertRaises(ValueError):
                image.require_no_attachments()

    def test_accepts_empty_attachment_inventory(self):
        result = image.subprocess.CompletedProcess([], 0, image.plistlib.dumps({'images': []}), b'')
        with mock.patch.object(image.subprocess, 'run', return_value=result):
            image.require_no_attachments()

if __name__ == '__main__':
    unittest.main()

class CallerInventoryTests(unittest.TestCase):
    def test_inventory_archives_raw_output_before_accepting_empty_list(self):
        with tempfile.TemporaryDirectory() as root:
            os.chmod(root, 0o700)
            archive = image.evidence.new_run(root, 'run-' + '4' * 32)
            output = image.plistlib.dumps({'images': []})
            result = image.subprocess.CompletedProcess([], 0, output, b'notice')
            with mock.patch.object(image.subprocess, 'run', return_value=result):
                image.require_no_attachments(archive, 1)
            with open(os.path.join(archive, 'operation-001.json')) as f:
                record = image.json.load(f)
            self.assertEqual(image.evidence.base64.b64decode(record['stdout_base64']), output)
            self.assertEqual(image.evidence.base64.b64decode(record['stderr_base64']), b'notice')

    def test_inventory_nonzero_is_archived_before_refusal(self):
        with tempfile.TemporaryDirectory() as root:
            os.chmod(root, 0o700)
            archive = image.evidence.new_run(root, 'run-' + '5' * 32)
            result = image.subprocess.CompletedProcess([], 9, b'partial', b'error')
            with mock.patch.object(image.subprocess, 'run', return_value=result):
                with self.assertRaises(ValueError):
                    image.require_no_attachments(archive, 1)
            with open(os.path.join(archive, 'operation-001.json')) as f:
                record = image.json.load(f)
            self.assertEqual(record['exit_code'], 9)
            self.assertEqual(image.evidence.base64.b64decode(record['stderr_base64']), b'error')

    def test_inventory_archival_failure_prevents_acceptance(self):
        with mock.patch.object(image.subprocess, 'run', return_value=image.subprocess.CompletedProcess([], 0, image.plistlib.dumps({'images': []}), b'')), mock.patch.object(image.evidence, 'store_command', side_effect=OSError('sync failure')):
            with self.assertRaises(OSError):
                image.require_no_attachments('/unused', 1)
