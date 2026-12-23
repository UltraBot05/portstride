"""Probe tests use real system calls in an ordinary private temporary folder."""
import errno
import os
import tempfile
import unittest
from unittest import mock

import m13_probe as probe


class ProbeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = temp.name

    def test_host_apfs_supports_everything_the_copier_needs(self):
        result = probe.probe(self.base)
        self.assertEqual(result['compatible'], {
            'private_modes': True, 'identity_stable_on_first_write': True, 'identity_stable_on_rename': True,
            'exclusive_rename': True, 'no_sidecars_from_plain_files': True, 'no_sidecars_after_xattr': True,
            'empty_identity_matches_by_name': True, 'source_unchanged_by_flush': True, 'chmod_accepted': True,
            'reserved_replace': True, 'empty_reserved_replace': True})
        self.assertEqual(result['rename_onto_existing']['errno'], errno.EEXIST)
        self.assertTrue(result['rename_onto_existing']['destination_unchanged'])

    def test_unsupported_exclusive_rename_is_a_result_not_a_crash(self):
        with mock.patch.object(probe, 'rename_exclusive', return_value=errno.ENOTSUP):
            result = probe.probe(self.base)
        self.assertFalse(result['compatible']['exclusive_rename'])
        self.assertEqual(result['rename_to_absent']['errno'], errno.ENOTSUP)

    def test_rename_that_overwrites_is_reported_incompatible(self):
        def clobber(source, destination):
            os.rename(source, destination)
            return 0
        with mock.patch.object(probe, 'rename_exclusive', side_effect=clobber):
            result = probe.probe(self.base)
        self.assertFalse(result['compatible']['exclusive_rename'])
        self.assertFalse(result['rename_onto_existing']['destination_unchanged'])

    def test_reserved_replace_is_checked_with_both_files_open(self):
        result = probe.probe(self.base)
        for size, name in ((0, 'empty_reserved_replace'), (9, 'reserved_replace')):
            seen = result[name]
            self.assertEqual((seen['errno'], seen['content_matches'], seen['source_name_absent']), (0, True, True))
            self.assertEqual(seen['open_file']['inode'], seen['by_name']['inode'])
            self.assertEqual(seen['by_name']['size'], size)

    def test_refused_replace_is_a_result_not_a_crash(self):
        with mock.patch.object(probe, 'replace', return_value=errno.EBUSY):
            result = probe.probe(self.base)
        self.assertFalse(result['compatible']['reserved_replace'])
        self.assertFalse(result['compatible']['empty_reserved_replace'])
        self.assertEqual(result['reserved_replace']['error'], 'EBUSY')

    def test_refused_chmod_is_a_result_not_a_crash(self):
        with mock.patch.object(probe.os, 'chmod', side_effect=PermissionError(errno.EPERM, 'no')):
            result = probe.probe(self.base)
        self.assertFalse(result['compatible']['chmod_accepted'])

    def test_sidecar_created_by_xattr_is_reported(self):
        def sidecar(path):
            with open(os.path.join(os.path.dirname(path), '._' + os.path.basename(path)), 'xb'):
                return 0
        with mock.patch.object(probe, 'set_xattr', side_effect=sidecar):
            result = probe.probe(self.base)
        self.assertTrue(result['compatible']['no_sidecars_from_plain_files'])
        self.assertFalse(result['compatible']['no_sidecars_after_xattr'])

    def test_only_its_own_new_folder_is_written(self):
        with open(self.base + '/existing', 'wb') as f:
            f.write(b'keep')
        result = probe.probe(self.base)
        self.assertEqual(sorted(os.listdir(self.base)), sorted(['existing', result['folder']]))
        with open(self.base + '/existing', 'rb') as f:
            self.assertEqual(f.read(), b'keep')


if __name__ == '__main__':
    unittest.main()
