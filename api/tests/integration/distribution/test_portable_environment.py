from __future__ import annotations

import json
import unittest
from pathlib import Path

from tests.integration.distribution._environment_support import launcher_fixture


class PortableEnvironmentTests(unittest.TestCase):
    def test_installed_server_uses_only_the_selected_app_and_project(self) -> None:
        with launcher_fixture(
            PYTHONPATH="/another/project",
            PYTHONHOME="/another/environment",
            EMPEROR_PROJECT_ADAPTER_COMMAND="wrong-project",
            WORKBENCH_PROJECT_ROOT="/another/project",
        ) as launcher:
            (backend,) = launcher.service_specs()
            project = launcher.REPOSITORY_ROOT
            environment = backend.environment
            self.assertEqual(backend.cwd, project)
            self.assertEqual(
                backend.command[:5],
                (
                    str(launcher._require_venv_python()),
                    "-I",
                    "-B",
                    "-m",
                    "emperor_workbench",
                ),
            )
            self.assertEqual(environment["WORKBENCH_STATIC_EXPORT"], "1")
            self.assertEqual(environment["WORKBENCH_PROJECT_ROOT"], str(project))
            for name in ("PYTHONPATH", "PYTHONHOME", "EMPEROR_PROJECT_ADAPTER_COMMAND"):
                self.assertNotIn(name, environment)
            self.assertEqual(
                environment["WORKBENCH_API_LOGS_ROOT"], str(project / "logs")
            )
            for name in ("snapshots", "state"):
                self.assertEqual(
                    environment[f"WORKBENCH_API_{name.upper()}_ROOT"],
                    str(launcher.RUNTIME_ROOT / name),
                )

    def test_custom_relative_paths_belong_to_the_project(self) -> None:
        with launcher_fixture(
            WORKBENCH_API_LOGS_ROOT="results",
            WORKBENCH_API_SNAPSHOTS_ROOT="private/snapshots",
            WORKBENCH_API_STATE_ROOT="private/jobs",
            WORKBENCH_API_ALLOW_UNSAFE_LOCAL_MUTATIONS="false",
            WORKBENCH_API_ALLOW_LOG_IMPORTS="false",
        ) as launcher:
            (backend,) = launcher.service_specs()
            for name, folder in (
                ("LOGS", "results"),
                ("SNAPSHOTS", "private/snapshots"),
                ("STATE", "private/jobs"),
            ):
                self.assertEqual(
                    Path(backend.environment[f"WORKBENCH_API_{name}_ROOT"]),
                    launcher.REPOSITORY_ROOT / folder,
                )
            for flag in ("ALLOW_UNSAFE_LOCAL_MUTATIONS", "ALLOW_LOG_IMPORTS"):
                self.assertEqual(backend.environment[f"WORKBENCH_API_{flag}"], "false")

    def test_development_frontend_targets_the_selected_backend_without_secrets(
        self,
    ) -> None:
        with launcher_fixture(
            WORKBENCH_BACKEND_PORT="43101",
            WORKBENCH_FRONTEND_PORT="43102",
            WORKBENCH_API_TOKEN="private",
            NEXT_PUBLIC_WORKBENCH_API_URL="https://other.invalid",
        ) as launcher:
            backend, frontend = launcher.service_specs(
                launcher._require_venv_python().parents[2]
            )
            self.assertEqual(backend.port, 43101)
            self.assertEqual(frontend.port, 43102)
            self.assertEqual(backend.environment["WORKBENCH_STATIC_EXPORT"], "0")
            self.assertEqual(backend.environment["WORKBENCH_API_TOKEN"], "private")
            self.assertFalse(
                any(k.startswith("WORKBENCH_API_") for k in frontend.environment)
            )
            self.assertEqual(
                frontend.environment["NEXT_PUBLIC_WORKBENCH_API_URL"],
                "http://127.0.0.1:43101",
            )
            self.assertEqual(
                frontend.environment["NEXT_PUBLIC_WORKBENCH_PROJECT_BOUND"], "1"
            )
            self.assertIn(
                "http://127.0.0.1:43102",
                json.loads(backend.environment["WORKBENCH_API_CORS_ORIGINS"]),
            )
            self.assertEqual(
                frontend.cwd, launcher._require_venv_python().parents[2] / "web"
            )

    def test_invalid_port_overrides_fail_before_startup(self) -> None:
        for port in ("0", "65536", "invalid"):
            with (
                self.subTest(port=port),
                launcher_fixture(WORKBENCH_BACKEND_PORT=port) as launcher,
            ):
                with self.assertRaises(SystemExit):
                    launcher.service_specs()


if __name__ == "__main__":
    unittest.main()
