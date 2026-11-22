import os
import tempfile
import unittest
from unittest import mock

import m13_image_create as image


class CreationTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
