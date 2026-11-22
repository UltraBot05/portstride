import unittest
from m13_attachment_evidence import correlate


class AttachmentEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.path = '/private/tmp/run/image.dmg'
        self.root = '/private/tmp/run/mounts'
        self.device = '/dev/disk42'
        self.mount = self.root + '/PortstrideM13'
        self.attach = {'system-entities': [{'dev-entry': self.device}, {'dev-entry': '/dev/disk42s1', 'mount-point': self.mount}]}
        self.info = {'images': [{'image-path': self.path, 'system-entities': [{'dev-entry': self.device}, {'dev-entry': '/dev/disk42s1', 'mount-point': self.mount}]}]}

    def test_correlates_unique_matching_attachment(self):
        self.assertEqual(correlate(self.path, self.root, self.attach, self.info), self.mount)

    def test_rejects_different_backing(self):
        self.info['images'][0]['image-path'] = '/private/tmp/other.dmg'
        with self.assertRaises(ValueError):
            correlate(self.path, self.root, self.attach, self.info)

    def test_rejects_duplicate_backing(self):
        self.info['images'].append(self.info['images'][0])
        with self.assertRaises(ValueError):
            correlate(self.path, self.root, self.attach, self.info)

    def test_rejects_missing_device(self):
        self.info['images'][0]['system-entities'] = [{'dev-entry': '/dev/disk99', 'mount-point': self.mount}]
        with self.assertRaises(ValueError):
            correlate(self.path, self.root, self.attach, self.info)

    def test_rejects_mount_outside_root(self):
        self.attach['system-entities'][1]['mount-point'] = '/private/tmp/elsewhere'
        with self.assertRaises(ValueError):
            correlate(self.path, self.root, self.attach, self.info)

    def test_rejects_ambiguous_mounts(self):
        self.attach['system-entities'].append({'dev-entry': '/dev/disk42s2', 'mount-point': self.root + '/other'})
        with self.assertRaises(ValueError):
            correlate(self.path, self.root, self.attach, self.info)

    def test_rejects_sibling_prefix_and_traversal(self):
        for path in [self.root + '-other/volume', self.root + '/../outside']:
            self.attach['system-entities'][1]['mount-point'] = path
            with self.assertRaises(ValueError):
                correlate(self.path, self.root, self.attach, self.info)
