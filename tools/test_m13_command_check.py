"""Runs the real debug build on ordinary private temporary folders."""
import os
import tempfile
import unittest

import m13_command_check as check

BINARY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'target/debug/portstride')


@unittest.skipUnless(os.path.exists(BINARY), 'needs `cargo build`')
class CommandCheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir='/private/tmp')
        self.addCleanup(temp.cleanup)
        self.mount = temp.name

    def test_real_command_passes_on_the_host_volume(self):
        report = check.check(BINARY, self.mount, portable=False)
        self.assertEqual((report['result'], report['sidecars_skipped_on_copy_back']), ('passed', 0))
        self.assertEqual([s['exit'] for s in report['steps']], [0, 1, 0, 0, 3])

    def test_shared_top_folder_is_a_finding_not_a_failure(self):
        os.chmod(self.mount, 0o775)
        self.assertEqual(check.check(BINARY, self.mount, portable=False)['result'], 'top folder refused')
        self.assertEqual(os.listdir(self.mount), [])

    def test_wrong_result_raises(self):
        with self.assertRaises((ValueError, FileNotFoundError)):
            check.check('/usr/bin/true', self.mount, portable=False)


if __name__ == '__main__':
    unittest.main()
