from __future__ import annotations

import os
import unittest
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from emperor_workbench.settings import WorkbenchApiSettings


class ProjectPathsTests(unittest.TestCase):
    def test_defaults_and_overrides_are_project_scoped(self) -> None:
        with TemporaryDirectory() as temporary, chdir(temporary):
            root = Path.cwd()
            private = root / "apps/workbench/runtime"
            with patch.dict(
                os.environ, {"WORKBENCH_PROJECT_ROOT": str(root)}, clear=True
            ):
                settings = WorkbenchApiSettings()
                self.assertEqual(Path(settings.state_root), private / "state")
                self.assertEqual(Path(settings.snapshots_root), private / "snapshots")
                self.assertEqual(Path(settings.logs_root), root / "logs")
                os.environ["WORKBENCH_RUNTIME_ROOT"] = "custom-runtime"
                custom = WorkbenchApiSettings()
                self.assertEqual(Path(custom.state_root), root / "custom-runtime/state")
                self.assertEqual(
                    Path(custom.snapshots_root), root / "custom-runtime/snapshots"
                )
                os.environ["WORKBENCH_API_LOGS_ROOT"] = "output/run-logs"
                os.environ["WORKBENCH_API_STATE_ROOT"] = str(root / "state")
                os.environ["WORKBENCH_API_SNAPSHOTS_ROOT"] = "saved"
                settings = WorkbenchApiSettings()
                self.assertEqual(Path(settings.logs_root), root / "output/run-logs")
                self.assertEqual(Path(settings.state_root), root / "state")
                self.assertEqual(Path(settings.snapshots_root), root / "saved")
                self.assertFalse(private.exists())

    def test_wrong_project_and_overlapping_state_are_rejected(self) -> None:
        with TemporaryDirectory() as temporary, chdir(temporary):
            root = Path.cwd()
            with patch.dict(
                os.environ, {"WORKBENCH_PROJECT_ROOT": str(root.parent)}, clear=True
            ):
                with self.assertRaisesRegex(ValueError, "current project"):
                    WorkbenchApiSettings()
                os.environ["WORKBENCH_PROJECT_ROOT"] = str(root)
                for path in (
                    ".",
                    "..",
                    "apps/workbench",
                    "apps/workbench/runtime/state/logs",
                    "apps/workbench/releases/one/venv",
                    "apps/workbench/cache",
                    "tools",
                    "tests",
                    "torchenv",
                    "src",
                    ".git",
                ):
                    with (
                        self.subTest(path=path),
                        self.assertRaisesRegex(ValueError, "must be separate"),
                    ):
                        WorkbenchApiSettings(logs_root=path)
