"""Exercise the same OS lock used by installation and service control."""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import launcher


class LauncherLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        app = self.project / "apps/workbench"
        app.mkdir(parents=True)
        self.enterContext(patch.object(launcher, "APP_ROOT", app))
        self.path = app / "launcher.lock"

    def probe(self) -> str:
        # A fresh interpreter has no site packages or shared in-process state.
        script = """
import sys
sys.path.insert(0, sys.argv[1])
import launcher
try:
    with launcher.launcher_lock(timeout=0.1):
        print("acquired")
except TimeoutError:
    print("busy")
"""
        return subprocess.check_output(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                "-c",
                script,
                str(Path(launcher.__file__).parent),
            ],
            cwd=self.project,
            timeout=10,
            text=True,
        ).strip()

    def test_other_process_times_out_then_acquires_after_exception(self) -> None:
        self.path.write_bytes(b"preserve")
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            with launcher.launcher_lock():
                self.assertEqual(self.probe(), "busy")
                raise RuntimeError("interrupted")
        self.assertEqual(self.probe(), "acquired")
        self.assertEqual(self.path.read_bytes(), b"preserve")

    def test_unrelated_os_error_is_not_treated_as_contention(self) -> None:
        error = OSError(errno.EIO, "lock failure")
        with (
            patch.object(launcher, "_set_launcher_lock", side_effect=error),
            self.assertRaises(OSError) as raised,
            launcher.launcher_lock(timeout=0),
        ):
            self.fail("Entered an unlocked section")
        self.assertIs(raised.exception, error)

    def test_refuses_linked_lock_file(self) -> None:
        target = self.project / "other"
        target.write_bytes(b"unrelated")
        for create_link in (os.link, os.symlink):
            with self.subTest(link=create_link.__name__):
                try:
                    create_link(target, self.path)
                except OSError as error:
                    self.skipTest(str(error))
                with self.assertRaises(SystemExit), launcher.launcher_lock():
                    self.fail("Locked a linked file")
                self.assertEqual(target.read_bytes(), b"unrelated")
                self.path.unlink()

    def test_refuses_linked_app_directory(self) -> None:
        target = self.project / "other"
        target.mkdir()
        self.path.parent.rmdir()
        try:
            self.path.parent.symlink_to(target, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        with self.assertRaises(SystemExit), launcher.launcher_lock():
            self.fail("Created a lock outside Workbench")
        self.assertEqual(list(target.iterdir()), [])
