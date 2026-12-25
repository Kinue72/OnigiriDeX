#!/usr/bin/env python3
"""scripts/keep_source_times.py decides what the kernel build skips: a wrong time ships old code."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'keep_source_times.py'


class KeepSourceTimesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='source-times-')
        self.addCleanup(temp.cleanup)
        self.tree, self.record = Path(temp.name, 'tree'), Path(temp.name, 'times.json')
        self.tree.mkdir()
        self.git('init', '-q')
        self.clock = 1_000_000_000
        self.write('fs.h', 'stock')
        self.git('add', '.')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'stock')

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.tree), *args], check=True)

    def write(self, name, text):
        """Writes a file the way patching does: always with a new time."""
        self.clock += 10
        path = self.tree / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        os.utime(path, (self.clock, self.clock))
        return self.clock

    def build(self):
        subprocess.run([sys.executable, str(SCRIPT), str(self.record), str(self.tree)], check=True, capture_output=True)
        return lambda name: int((self.tree / name).stat().st_mtime)

    def test_the_same_patch_again_keeps_the_time(self):
        first = self.write('fs.h', 'patched')
        self.build()
        self.write('fs.h', 'stock')
        self.write('fs.h', 'patched')
        self.assertEqual(self.build()('fs.h'), first)

    def test_other_content_is_new_even_when_it_was_built_before(self):
        self.write('fs.h', 'one')
        self.build()
        second = self.write('fs.h', 'two')
        self.assertEqual(self.build()('fs.h'), second)
        third = self.write('fs.h', 'one')
        self.assertEqual(self.build()('fs.h'), third)

    def test_a_patch_left_out_and_back_is_new_both_times(self):
        self.write('fs.h', 'patched')
        self.build()
        stock = self.write('fs.h', 'stock')
        self.assertEqual(self.build()('fs.h'), stock)
        back = self.write('fs.h', 'patched')
        self.assertEqual(self.build()('fs.h'), back)

    def test_files_of_a_cloned_repository_count(self):
        first = self.write('KernelSU/core.c', 'code')
        subprocess.run(['git', 'init', '-q', str(self.tree / 'KernelSU')], check=True)
        self.build()
        self.write('KernelSU/core.c', 'code')
        self.assertEqual(self.build()('KernelSU/core.c'), first)


if __name__ == '__main__':
    unittest.main()
