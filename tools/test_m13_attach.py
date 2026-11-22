import json
import os
import plistlib
import tempfile
import unittest
from unittest import mock
import m13_attach as attach


class AttachTests(unittest.TestCase):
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
