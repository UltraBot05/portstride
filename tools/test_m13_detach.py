import unittest
from unittest import mock

import m13_detach


class DetachTests(unittest.TestCase):
    def test_unavailable_hierarchy_blocks_detach_without_running_commands(self):
        with mock.patch('subprocess.run') as run:
            with self.assertRaisesRegex(RuntimeError, 'independent APFS hierarchy'):
                m13_detach.detach()
        run.assert_not_called()
