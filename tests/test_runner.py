"""The test runner selects the same Python for unittest and the hooks Git launches."""
import os
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

from _helpers import BIN, Box


class TestRunner(Box):
    def test_hooks_use_the_suite_interpreter_when_path_selects_another_command(self):
        root = Path(self.box)
        (root / 'tests').mkdir()
        (root / 'tests' / 'test_interpreter.py').write_text(
            'import subprocess, sys, unittest\n'
            'from telonion import hook\n'
            'class Interpreter(unittest.TestCase):\n'
            '    def test_hook(self):\n'
            '        version = subprocess.check_output([hook.PY, "-c", "import sys; print(sys.version)"], text=True)\n'
            '        self.assertEqual(version.strip(), sys.version)\n')
        other = root / 'python3'
        other.write_text('#!/bin/sh\nexit 1\n')
        other.chmod(0o700)
        runner = runpy.run_path(str(Path(BIN).with_name('test')))['main']
        env = dict(PATH=str(root), PYTHONPATH=str(Path(BIN).parent.parent), HEAVY='off')
        with patch.dict(os.environ, env), patch.dict(runner.__globals__, ROOT=root, pythons=lambda: [sys.executable]):
            self.assertEqual(runner(), 0)
