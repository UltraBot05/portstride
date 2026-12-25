import argparse
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import bench_copy

COPY = """#!/bin/sh
cp -R "$2" "$4/"
"""


class BenchCopy(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.source = self.work / "source"
        self.source.mkdir()
        bench_copy.create(self.source, [("a/b", 9), ("c", 0)], random.Random(1))

    def program(self, text):
        path = self.work / "program"
        path.write_text(text)
        path.chmod(0o755)
        return ("name", str(path), None)

    def run_once(self, text):
        expected = bench_copy.digests(self.source)
        return bench_copy.run_once(self.program(text), self.source, expected, self.work)

    def test_a_correct_copy_is_timed_and_removed(self):
        self.assertGreater(self.run_once(COPY), 0)
        self.assertEqual(list(self.work.glob("copy-*")), [])

    def test_wrong_missing_and_extra_files_are_errors(self):
        for change in ('echo x >> "$4/source/c"', 'rm "$4/source/c"', 'echo x > "$4/left"'):
            with self.subTest(change), self.assertRaisesRegex(RuntimeError, "differs"):
                self.run_once(COPY + change + "\n")

    def test_a_failed_program_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "exit 3"):
            self.run_once("#!/bin/sh\nexit 3\n")

    def test_workloads_are_repeatable_and_bounded(self):
        for name in ("tiny", "tree", "mixed", "large", "single", "uniform-64"):
            first = bench_copy.sizes(name, 1, random.Random(5))
            self.assertEqual(first, bench_copy.sizes(name, 1, random.Random(5)))
            self.assertEqual(len({path for path, _ in first}), len(first))
            self.assertLessEqual(sum(size for _, size in first), 2 * 1024**3)

    def test_another_destination_is_used_and_left_as_it_was(self):
        destination = self.work / "drive"
        destination.mkdir()
        (destination / "mine").write_text("keep")
        seen = self.work / "seen"
        _, program, _ = self.program(f'#!/bin/sh\necho "$4" > "{seen}"\ncp -R "$2" "$4/"\ntouch "$4/._x"\n')
        arguments = ["--work", str(self.work), "--destination", str(destination), "--workload", "tiny",
                     "--scale", "0.001", "--repeat", "1", "--variant", f"a={program}"]
        subprocess.run([sys.executable, bench_copy.__file__, *arguments], check=True, capture_output=True)
        self.assertTrue(seen.read_text().startswith(f"{destination}/portstride-bench-"))
        self.assertEqual([p.name for p in destination.iterdir()], ["mine"])
        self.assertEqual((destination / "mine").read_text(), "keep")

    def test_variants(self):
        self.assertEqual(bench_copy.parse_variant("a=/x@4"), ("a", "/x", 4))
        self.assertEqual(bench_copy.parse_variant("a=/x"), ("a", "/x", None))
        with self.assertRaises(argparse.ArgumentTypeError):
            bench_copy.parse_variant("a")


if __name__ == "__main__":
    unittest.main()
