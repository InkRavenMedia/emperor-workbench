"""Install and control a local release without changing the model project."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.integration.distribution._environment_support import (
    launcher_fixture,
    load_tool,
)


class AppBoundaryTests(unittest.TestCase):
    def test_data_override_does_not_redirect_control_files_or_change_host(self):
        with launcher_fixture(WORKBENCH_RUNTIME_ROOT="src") as launcher:
            project = launcher.REPOSITORY_ROOT
            source = project / "src"
            source.mkdir()
            marker = source / "backend.json"
            marker.write_bytes(b"untouched")
            permissions = source.stat().st_mode
            (service,) = launcher.service_specs()
            self.assertEqual(
                service.metadata_path.parent, launcher.APP_ROOT / "runtime"
            )
            self.assertEqual(
                service.environment["WORKBENCH_API_STATE_ROOT"], str(source / "state")
            )
            for action in ("status", "stop"):
                self.assertEqual(launcher.workbench(action), 0)
            self.assertEqual(source.stat().st_mode, permissions)
            self.assertEqual(marker.read_bytes(), b"untouched")
            self.assertEqual(list(source.iterdir()), [marker])

    def test_service_environment_keeps_all_generated_files_local(self):
        with launcher_fixture() as launcher:
            (service,) = launcher.service_specs()
            for name in (
                "TEMP",
                "TMP",
                "TMPDIR",
                "XDG_CACHE_HOME",
                "MPLCONFIGDIR",
                "TORCH_HOME",
                "HF_HOME",
                "PIP_CACHE_DIR",
                "npm_config_cache",
                "WORKBENCH_API_STATE_ROOT",
                "WORKBENCH_API_SNAPSHOTS_ROOT",
            ):
                with self.subTest(name=name):
                    self.assertTrue(
                        Path(service.environment[name]).is_relative_to(
                            launcher.APP_ROOT
                        )
                    )
            self.assertEqual(service.environment["PYTHONDONTWRITEBYTECODE"], "1")
            self.assertFalse((launcher.APP_ROOT / "cache").exists())

    @unittest.skipIf(os.name == "nt", "symlink creation may need privileges")
    def test_redirected_caches_and_releases_are_rejected(self):
        with launcher_fixture() as launcher:
            app = launcher.APP_ROOT
            cache = app / "cache"
            cache.mkdir()
            (cache / "torch").symlink_to(launcher.REPOSITORY_ROOT)
            with self.assertRaisesRegex(SystemExit, "link-like"):
                launcher.cache_environment()
            release = launcher._require_venv_python().parents[2]
            release.rename(app / "renamed")
            release.symlink_to(app / "renamed")
            with self.assertRaisesRegex(SystemExit, "linked Workbench release"):
                launcher._registration()

    def test_install_refuses_foreign_project_and_unknown_content(self):
        with launcher_fixture() as launcher:
            installer = load_tool("install")
            app = launcher.APP_ROOT
            manifest = app / "install.json"
            foreign = json.loads(manifest.read_text())
            foreign["project"] += "-other"
            manifest.write_text(json.dumps(foreign))
            with (
                patch.object(installer, "launcher", launcher),
                patch.object(launcher, "check_host"),
                patch.object(sys, "prefix", str(launcher.REPOSITORY_ROOT / "torchenv")),
                patch.object(installer, "_build_release") as build,
            ):
                with self.assertRaisesRegex(SystemExit, "foreign"):
                    installer.install(development=False)
                manifest.unlink()
                marker = app / "mine"
                marker.write_bytes(b"protected")
                with self.assertRaisesRegex(SystemExit, "unrecognized"):
                    installer.install(development=False)
                self.assertEqual(marker.read_bytes(), b"protected")
                build.assert_not_called()

    def test_failed_upgrade_keeps_the_active_release_and_state(self):
        with launcher_fixture() as launcher:
            installer = load_tool("install")
            app = launcher.APP_ROOT
            original = (app / "install.json").read_bytes()
            python = launcher._require_venv_python()
            marker = app / "runtime" / "jobs"
            marker.write_bytes(b"preserved")
            with (
                patch.object(installer, "launcher", launcher),
                patch.object(launcher, "check_host"),
                patch.object(sys, "prefix", str(launcher.REPOSITORY_ROOT / "torchenv")),
                patch.object(installer.tempfile, "tempdir", None),
                patch.object(installer, "_build_release", side_effect=RuntimeError),
                self.assertRaises(RuntimeError),
            ):
                installer.install(development=False)
            self.assertEqual((app / "install.json").read_bytes(), original)
            self.assertTrue(python.is_file())
            self.assertEqual(marker.read_bytes(), b"preserved")
            self.assertEqual(list((app / "releases").iterdir()), [python.parents[2]])

    def test_installed_commands_belong_to_the_app(self):
        with launcher_fixture() as launcher:
            installer = load_tool("install")
            app = launcher.APP_ROOT
            release = launcher._require_venv_python().parents[2]
            with patch.object(installer, "launcher", launcher):
                installer._publish(release, development=False)
            for name in ("run", "run.cmd", "launcher.py"):
                self.assertEqual(
                    (app / name).read_bytes(),
                    (installer.ROOT / "tools" / name).read_bytes(),
                )
            if os.name != "nt":
                self.assertTrue(os.access(app / "run", os.X_OK))
            self.assertEqual(list(launcher.REPOSITORY_ROOT.iterdir()), [app.parent])

    def test_failed_publication_restores_previous_commands_and_release(self):
        with launcher_fixture() as launcher:
            installer = load_tool("install")
            app = launcher.APP_ROOT
            release = launcher._require_venv_python().parents[2]
            old = (app / "install.json").read_bytes()
            (app / "launcher.py").write_bytes(b"old launcher")
            replace = os.replace

            def fail_switch(source, destination):
                if destination == app / "install.json":
                    raise PermissionError("locked")
                replace(source, destination)

            with (
                patch.object(installer, "launcher", launcher),
                patch.object(os, "replace", side_effect=fail_switch),
                self.assertRaises(PermissionError),
            ):
                installer._publish(release, development=True)
            self.assertEqual((app / "install.json").read_bytes(), old)
            self.assertEqual((app / "launcher.py").read_bytes(), b"old launcher")
            self.assertFalse((app / "run").exists())
            self.assertFalse((app / "run.cmd").exists())

    def test_only_development_frontend_waits_for_a_cold_page_build(self):
        with launcher_fixture() as launcher:
            release = launcher._require_venv_python().parents[2]
            backend, frontend = launcher.service_specs(release)
            with (
                patch.object(launcher.time, "monotonic", side_effect=[0, 50, 0, 50]),
                patch.object(launcher, "_http_ready", return_value=True) as ready,
            ):
                launcher._wait_ready(frontend, _Running())
                ready.assert_called_once_with(frontend.ready_url, timeout=5.0)
                with self.assertRaisesRegex(SystemExit, "did not become HTTP-ready"):
                    launcher._wait_ready(backend, _Running())


class _Running:
    def is_running(self):
        return True

    def status(self):
        return "running"
