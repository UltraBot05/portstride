import json
import os
import plistlib
import tempfile
import unittest
from unittest import mock
import m13_attach as attach


class AttachTests(unittest.TestCase):
    def setUp(self):
        archive = tempfile.TemporaryDirectory()
        self.addCleanup(archive.cleanup)
        os.chmod(archive.name, 0o700)
        self.archive = archive.name
        self.checkpoint_patcher = mock.patch.object(attach, 'require_creation_checkpoint', return_value=self.archive)
        self.addCleanup(self.checkpoint_patcher.stop)
        self.creation_checkpoint = self.checkpoint_patcher.start()
        mount_patcher = mock.patch.object(attach, 'verify_mount', return_value={'identity': [7, 2], 'filesystem': 'apfs'})
        self.addCleanup(mount_patcher.stop)
        self.verify_mount = mount_patcher.start()

    def fixture(self, parent):
        root = os.path.join(parent, 'portstride-m13-' + 'a' * 32)
        os.mkdir(root, 0o700)
        manifest = os.path.join(root, 'manifest.jsonl')
        image = os.path.join(root, 'image.dmg')
        with open(image, 'xb') as f:
            f.write(b'mock')
        with open(manifest, 'x') as f:
            os.chmod(manifest, 0o600)
            def ident(p):
                s = os.stat(p)
                return [s.st_dev, s.st_ino]
            records = [{'version': 1, 'run': os.path.basename(root), 'image': 'image.dmg', 'parent': ident(parent), 'root': ident(root), 'manifest': ident(manifest), 'state': 'prepared'}, {'state': 'command_returned', 'exit_code': 0}, {'state': 'created', 'identity': ident(image)}]
            for record in records:
                f.write(json.dumps(record) + '\n')
        return root, image

    def test_refuses_changed_image_before_command(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, image = self.fixture(parent)
            os.unlink(image)
            os.symlink('/dev/null', image)
            with mock.patch.object(attach.subprocess, 'run') as run:
                with self.assertRaises((OSError, ValueError)):
                    attach.attach(root)
                run.assert_not_called()

    def test_successful_mock_records_preliminary_only(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, image = self.fixture(parent)
            mount = root + '/mounts/volume'
            entities = [{'dev-entry': '/dev/disk42'}, {'dev-entry': '/dev/disk42s1', 'mount-point': mount}]
            results = [{'images': []}, {'system-entities': entities}, {'images': [{'image-path': image, 'system-entities': entities}]}]
            def run(command, **kwargs):
                return attach.subprocess.CompletedProcess(command, 0, plistlib.dumps(results.pop(0)), b'')
            with mock.patch.object(attach.subprocess, 'run', side_effect=run):
                result = attach.attach(root)
            self.assertEqual(result, mount)
            with open(root + '/manifest.jsonl') as f:
                self.assertEqual(json.loads(f.readlines()[-1])['state'], 'attachment_preliminary')

    def test_preexisting_attachment_stops_before_attach(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, image = self.fixture(parent)
            existing = attach.subprocess.CompletedProcess([], 0, plistlib.dumps({'images': [{'image-path': image}]}), b'')
            with mock.patch.object(attach.subprocess, 'run', return_value=existing) as run:
                with self.assertRaises(ValueError):
                    attach.attach(root)
                self.assertEqual(run.call_count, 1)

    def test_attach_failure_leaves_started_record(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, _ = self.fixture(parent)
            before = attach.subprocess.CompletedProcess([], 0, plistlib.dumps({'images': []}), b'')
            failed = attach.subprocess.CompletedProcess([], 1, b'', b'failed')
            with mock.patch.object(attach.subprocess, 'run', side_effect=[before, failed]) as run:
                with self.assertRaises(RuntimeError):
                    attach.attach(root)
                self.assertEqual(run.call_count, 2)
            with open(root + '/manifest.jsonl') as f:
                self.assertEqual(json.loads(f.readlines()[-1])['state'], 'attach_started')

    def test_uncorrelated_live_info_remains_unverified(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, _ = self.fixture(parent)
            results = [{'images': []}, {'system-entities': [{'dev-entry': '/dev/disk42', 'mount-point': root + '/mounts/volume'}]}, {'images': []}]
            def run(command, **kwargs):
                return attach.subprocess.CompletedProcess(command, 0, plistlib.dumps(results.pop(0)), b'')
            with mock.patch.object(attach.subprocess, 'run', side_effect=run):
                with self.assertRaises(ValueError):
                    attach.attach(root)
            with open(root + '/manifest.jsonl') as f:
                self.assertEqual(json.loads(f.readlines()[-1])['state'], 'attach_started')

    def test_existing_attachment_with_alias_stops_before_attach(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, _ = self.fixture(parent)
            existing = attach.subprocess.CompletedProcess([], 0, plistlib.dumps({'images': [{'image-path': '/alias/image.dmg'}]}), b'')
            with mock.patch.object(attach.subprocess, 'run', return_value=existing) as run:
                with self.assertRaises(ValueError):
                    attach.attach(root)
                self.assertEqual(run.call_count, 1)

    def test_write_all_retries_short_and_interrupted_writes(self):
        with mock.patch.object(attach.os, 'write', side_effect=[InterruptedError(), 2, 3]) as write:
            attach.write_all(10, b'hello')
        self.assertEqual(write.call_count, 3)
        self.assertEqual(write.call_args_list[-1].args[1], b'llo')

    def test_write_all_rejects_zero_progress(self):
        with mock.patch.object(attach.os, 'write', return_value=0):
            with self.assertRaises(OSError):
                attach.write_all(10, b'hello')

    def test_failed_manifest_write_prevents_attach(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, _ = self.fixture(parent)
            before = attach.subprocess.CompletedProcess([], 0, plistlib.dumps({'images': []}), b'')
            with mock.patch.object(attach.subprocess, 'run', return_value=before) as run, mock.patch.object(attach.os, 'write', return_value=0):
                with self.assertRaises(OSError):
                    attach.attach(root)
                self.assertEqual(run.call_count, 1)

class AttachmentArchiveTests(AttachTests):
    def test_missing_creation_archive_stops_before_hdiutil(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, _ = self.fixture(parent)
            self.checkpoint_patcher.stop()
            with mock.patch.object(attach.creation, 'EVIDENCE_ROOT', self.archive), mock.patch.object(attach.subprocess, 'run') as run:
                with self.assertRaises(FileNotFoundError):
                    attach.attach(root)
                run.assert_not_called()

    def test_success_archives_attachment_commands_and_manifest(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, image = self.fixture(parent)
            mount = root + '/mounts/volume'
            entities = [{'dev-entry': '/dev/disk42'}, {'dev-entry': '/dev/disk42s1', 'mount-point': mount}]
            data = [{'images': []}, {'system-entities': entities}, {'images': [{'image-path': image, 'system-entities': entities}]}]
            def fake_run(command, **kwargs):
                return attach.subprocess.CompletedProcess(command, 0, plistlib.dumps(data.pop(0)), b'notice')
            with mock.patch.object(attach.subprocess, 'run', side_effect=fake_run):
                self.assertEqual(attach.attach(root), mount)
            for number in (4, 5, 6):
                with open(os.path.join(self.archive, f'operation-{number:03}.json')) as f:
                    record = json.load(f)
                self.assertEqual(record['exit_code'], 0)
                self.assertEqual(attach.base64.b64decode(record['stderr_base64']), b'notice')
            self.assertTrue(os.path.exists(os.path.join(self.archive, 'manifest-005.jsonl.complete')))

    def test_archive_failure_before_attach_blocks_mutation(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, _ = self.fixture(parent)
            before = attach.subprocess.CompletedProcess([], 0, plistlib.dumps({'images': []}), b'')
            with mock.patch.object(attach.subprocess, 'run', return_value=before) as run, mock.patch.object(attach.evidence, 'store_command', side_effect=OSError('archive failed')):
                with self.assertRaises(OSError):
                    attach.attach(root)
            self.assertEqual(run.call_count, 1)
            self.assertNotIn('mounts', os.listdir(root))

    def test_invalid_creation_operation_checkpoint_blocks_attachment(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, _ = self.fixture(parent)
            self.checkpoint_patcher.stop()
            archive = attach.evidence.new_run(self.archive, 'run-' + 'a' * 32)
            with mock.patch.object(attach.creation, 'EVIDENCE_ROOT', self.archive), mock.patch.object(attach.subprocess, 'run') as run:
                with self.assertRaises(FileNotFoundError): attach.attach(root)
                run.assert_not_called()
            self.assertEqual(os.listdir(archive), [])

    def test_nonzero_attach_is_archived_without_retry(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, _ = self.fixture(parent)
            before = attach.subprocess.CompletedProcess([], 0, plistlib.dumps({'images': []}), b'')
            failed = attach.subprocess.CompletedProcess([], 7, b'partial', b'failed')
            with mock.patch.object(attach.subprocess, 'run', side_effect=[before, failed]) as run:
                with self.assertRaises(RuntimeError): attach.attach(root)
            self.assertEqual(run.call_count, 2)
            with open(os.path.join(self.archive, 'operation-005.json')) as f: record=json.load(f)
            self.assertEqual(record['exit_code'], 7)
            self.assertEqual(attach.base64.b64decode(record['stdout_base64']), b'partial')

    def test_post_attach_archive_failure_preserves_uncertain_state(self):
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-', dir='/private/tmp') as parent:
            root, _ = self.fixture(parent)
            before = attach.subprocess.CompletedProcess([], 0, plistlib.dumps({'images': []}), b'')
            attached = attach.subprocess.CompletedProcess([], 0, plistlib.dumps({'system-entities': []}), b'')
            actual_store = attach.evidence.store_command
            def fail_live(archive, name, *args):
                if name == 'operation-006.json': raise OSError('post-attach archival failed')
                return actual_store(archive, name, *args)
            with mock.patch.object(attach.subprocess, 'run', side_effect=[before, attached, attached]) as run, mock.patch.object(attach.evidence, 'store_command', side_effect=fail_live):
                with self.assertRaises(OSError): attach.attach(root)
            self.assertEqual(run.call_count, 3)
            with open(os.path.join(self.archive, 'operation-005.json')) as f: self.assertEqual(json.load(f)['exit_code'], 0)

class MountObservationTests(unittest.TestCase):
    def test_fat32_requires_reported_subtype(self):
        for reported, accepted in (('MS-DOS FAT32', True), ('MS-DOS FAT16', False), (None, False)):
            with self.subTest(reported=reported), tempfile.TemporaryDirectory() as archive:
                os.chmod(archive, 0o700)
                mount = os.path.join(archive, 'PSM13')
                os.mkdir(mount, 0o700)
                info = {'MountPoint': mount, **({'FilesystemName': reported} if reported else {})}
                results = [attach.subprocess.CompletedProcess([], 0, f'/dev/disk4s1 on {mount} (msdos, local)\n'.encode(), b''),
                           attach.subprocess.CompletedProcess([], 0, plistlib.dumps(info), b'')]
                with mock.patch.object(attach.subprocess, 'run', side_effect=results), mock.patch.object(attach.os, 'fpathconf', return_value=0):
                    if accepted:
                        self.assertEqual(attach.verify_mount(mount, archive, 'fat32')['filesystem'], 'msdos')
                    else:
                        with self.assertRaises(ValueError): attach.verify_mount(mount, archive, 'fat32')

    def test_nonzero_mount_check_is_archived_and_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as archive:
            os.chmod(archive, 0o700)
            failed = attach.subprocess.CompletedProcess([], 3, b'partial', b'mount error')
            with mock.patch.object(attach.subprocess, 'run', return_value=failed):
                with self.assertRaises(ValueError): attach.verify_mount('/unused', archive, 'apfs')
            with open(os.path.join(archive, 'operation-007.json')) as f: record=json.load(f)
            self.assertEqual(record['exit_code'], 3)
            self.assertEqual(attach.base64.b64decode(record['stderr_base64']), b'mount error')

    def test_mount_output_is_archived_before_case_mismatch_refusal(self):
        with tempfile.TemporaryDirectory() as archive:
            os.chmod(archive, 0o700)
            mount = os.path.join(archive, 'PortstrideM13')
            os.mkdir(mount, 0o700)
            output = ('/dev/disk42 on ' + mount + ' (apfs, local)\n').encode()
            result = attach.subprocess.CompletedProcess([], 0, output, b'notice')
            with mock.patch.object(attach.subprocess, 'run', return_value=result), mock.patch.object(attach.os, 'fpathconf', return_value=0):
                with self.assertRaises(ValueError): attach.verify_mount(mount, archive, 'case-sensitive-apfs')
            with open(os.path.join(archive, 'operation-007.json')) as f: record=json.load(f)
            self.assertEqual(attach.base64.b64decode(record['stdout_base64']), output)
            self.assertEqual(record['exit_code'], 0)
