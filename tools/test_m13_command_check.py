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
        self.assertEqual([s['exit'] for s in report['steps']][:8], [0, 1, 0, 0, 3, 0, 3, 3])

    def test_shared_top_folder_is_a_finding_not_a_failure(self):
        os.chmod(self.mount, 0o775)
        self.assertEqual(check.check(BINARY, self.mount, portable=False)['result'], 'top folder refused')
        self.assertEqual(os.listdir(self.mount), [])

    def test_equivalent_accents_match_but_other_differences_do_not(self):
        # exFAT lists names in decomposed form, whatever form they were created in.
        trees = []
        for folder, name, data in (('a', 'R\u00e9sum\u00e9', b'x'), ('b', 'Re\u0301sume\u0301', b'x'),
                                   ('c', 'Resume', b'x'), ('d', 'R\u00e9sum\u00e9', b'y')):
            check.put(f'{self.mount}/{folder}/{name}', data)
            trees.append(check.tree(f'{self.mount}/{folder}'))
        self.assertEqual(trees[0], trees[1])
        self.assertNotEqual(trees[0], trees[2])
        self.assertNotEqual(trees[0], trees[3])

    def test_wrong_result_raises(self):
        with self.assertRaises((ValueError, FileNotFoundError)):
            check.check('/usr/bin/true', self.mount, portable=False)


if __name__ == '__main__':
    unittest.main()
