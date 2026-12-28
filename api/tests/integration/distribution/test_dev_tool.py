from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.integration.distribution._environment_support import (
    launcher_fixture,
    load_tool,
)


class WorkbenchCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def test_workbench_cli_launches_the_canonical_asgi_target(self) -> None:
        from emperor_workbench.cli import main

        with (
            patch.dict(os.environ, {"WORKBENCH_BACKEND_PORT": "invalid"}),
            patch("uvicorn.run") as run,
        ):
            main(
                [
                    "--host",
                    "0.0.0.0",
                    "--port",
                    "43210",
                    "--reload",
                ]
            )

        run.assert_called_once_with(
            "emperor_workbench.api:app",
            host="0.0.0.0",
            port=43210,
            reload=True,
            reset_contextvars=True,
        )

    def test_reload_only_watches_the_bound_sources(self) -> None:
        from emperor_workbench import cli

        with (
            patch.dict(os.environ, {"WORKBENCH_PROJECT_ROOT": str(Path.cwd())}),
            patch("uvicorn.run") as run,
        ):
            cli.main(["--reload"])

        self.assertEqual(
            run.call_args.kwargs["reload_dirs"],
            [str(Path(cli.__file__).resolve().parent), str(Path.cwd() / "src")],
        )

    def test_workbench_cli_defaults_are_configurable_from_environment(self) -> None:
        from emperor_workbench.cli import main

        with (
            patch.dict(
                os.environ,
                {
                    "WORKBENCH_BACKEND_HOST": "127.0.0.2",
                    "WORKBENCH_BACKEND_PORT": "43211",
                },
            ),
            patch("uvicorn.run") as run,
        ):
            main([])

        run.assert_called_once_with(
            "emperor_workbench.api:app",
            host="127.0.0.2",
            port=43211,
            reload=False,
            reset_contextvars=True,
        )

    def test_canonical_workbench_cli_has_no_launch_module_alias(self) -> None:
        self.assertIsNone(
            importlib.util.find_spec("emperor_workbench.launch"),
        )


class PortableLauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.launcher = self.enterContext(launcher_fixture())

    def test_existing_ready_service_is_reported_as_reused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            spec = self.launcher.ServiceSpec(
                name="backend",
                port=9000,
                command=("server",),
                command_identity="test",
                cwd=Path(tmp),
                environment={},
                ready_url="http://localhost:9000",
            )
            observation = SimpleNamespace(process=SimpleNamespace(pid=123))
            with (
                patch.object(self.launcher, "RUNTIME_ROOT", Path(tmp)),
                patch.object(
                    self.launcher,
                    "_validated_runtime_process",
                    return_value=observation,
                ),
                patch.object(self.launcher, "_http_ready", return_value=True),
                patch.object(self.launcher.subprocess, "Popen") as spawn,
            ):
                self.assertFalse(self.launcher._start_service(spec))
                spawn.assert_not_called()

    def test_workbench_rollback_stops_only_a_newly_started_backend(self) -> None:
        for started_backend in (True, False):
            for frontend_fails in (True, False):
                with (
                    self.subTest(
                        started_backend=started_backend, frontend_fails=frontend_fails
                    ),
                    tempfile.TemporaryDirectory() as tmp,
                ):
                    backend, frontend = self.launcher.service_specs(Path(tmp))
                    outcomes = (
                        started_backend,
                        RuntimeError("frontend failed") if frontend_fails else True,
                    )
                    with (
                        patch.object(self.launcher, "RUNTIME_ROOT", Path(tmp)),
                        patch.object(
                            self.launcher,
                            "service_specs",
                            return_value=(backend, frontend),
                        ),
                        patch.object(
                            self.launcher,
                            "_registration",
                            return_value={
                                "project": str(self.launcher.REPOSITORY_ROOT),
                                "release": "a" * 32,
                                "developmentSource": str(Path(tmp)),
                            },
                        ),
                        patch.object(
                            self.launcher,
                            "_verify_workbench",
                        ),
                        patch.object(
                            self.launcher, "_start_service", side_effect=outcomes
                        ) as start,
                        patch.object(self.launcher, "_stop_service") as stop,
                    ):
                        if frontend_fails:
                            with self.assertRaisesRegex(
                                RuntimeError, "frontend failed"
                            ):
                                self.launcher.workbench("start")
                        else:
                            self.assertEqual(self.launcher.workbench("start"), 0)
                        self.assertEqual(
                            [call.args for call in start.call_args_list],
                            [(backend,), (frontend,)],
                        )
                        if frontend_fails and started_backend:
                            stop.assert_called_once_with(backend, quiet=True)
                        else:
                            stop.assert_not_called()

    def test_windows_service_job_names_are_scoped_and_validated(self) -> None:
        module = load_tool("_emperor_windows_jobs")
        release = self.launcher.APP_ROOT / "releases" / ("a" * 32)
        name = module.service_job_object_name("backend", 9999, release=release)
        self.assertRegex(
            name, r"^Local\\EmperorWorkbenchService-[a-f0-9]+-backend-9999$"
        )
        self.assertNotEqual(
            name,
            module.service_job_object_name(
                "backend", 9999, release=release.with_name("b" * 32)
            ),
        )
        self.assertNotEqual(
            name,
            module.service_job_object_name(
                "backend", 9999, release=release.parent / "other" / release.name
            ),
        )
        for service, port in (
            ("unsafe/name", 9999),
            ("backend", 0),
            ("backend", 65536),
        ):
            with self.subTest(service=service, port=port):
                with self.assertRaises(ValueError):
                    module.service_job_object_name(service, port, release=release)

    def test_windows_stop_requires_the_release_and_observed_pid(self) -> None:
        module = load_tool("_emperor_windows_jobs")
        (spec,) = self.launcher.service_specs()
        release = self.launcher.APP_ROOT / "releases" / ("a" * 32)
        name = module.service_job_object_name(spec.name, spec.port, release=release)
        with (
            patch.dict(sys.modules, {"_emperor_windows_jobs": module}),
            patch.object(module.WindowsJob, "open") as open_job,
        ):
            job = open_job.return_value
            self.launcher._terminate_windows_service_job("other", spec, 123)
            open_job.assert_not_called()
            job.process_ids.return_value = (456,)
            self.launcher._terminate_windows_service_job(name, spec, 123)
            job.terminate.assert_not_called()
            job.close.assert_called_once()
            job.process_ids.return_value = (123, 456)
            self.launcher._terminate_windows_service_job(name, spec, 123)
            job.terminate.assert_called_once_with(1)

    def test_windows_job_query_error_is_not_an_empty_job(self) -> None:
        module = load_tool("_emperor_windows_jobs")
        job = module.WindowsJob(Mock(), name="test")
        with (
            patch.object(job, "process_ids", side_effect=OSError("denied")),
            self.assertRaisesRegex(OSError, "denied"),
        ):
            job.has_processes()

    def test_windows_start_failure_rolls_back_the_created_job_directly(self) -> None:
        module = load_tool("_emperor_windows_jobs")
        (spec,) = self.launcher.service_specs()
        with (
            patch.dict(sys.modules, {"_emperor_windows_jobs": module}),
            patch.object(self.launcher, "_port_open", return_value=False),
            patch.object(self.launcher, "_protect_runtime_path"),
            patch.object(self.launcher, "os", wraps=os) as platform,
            patch.object(module.WindowsJob, "create") as create,
            patch("psutil.Process", side_effect=OSError("probe failed")),
            self.assertRaisesRegex(OSError, "probe failed"),
        ):
            platform.name = "nt"
            self.launcher._start_service(spec)
        job = create.return_value
        job.terminate.assert_called_once_with(1)
        job.start_suspended.return_value.wait.assert_called_once()

    @unittest.skipUnless(os.name == "posix", "uses a separate POSIX session")
    def test_post_spawn_failures_roll_back_without_trusting_pid_metadata(self) -> None:
        (spec,) = self.launcher.service_specs()
        for stage in ("observe", "metadata", "permissions", "readiness"):
            error = OSError(stage)
            with (
                self.subTest(stage=stage),
                patch.object(self.launcher, "_port_open", return_value=False),
                patch.object(self.launcher.subprocess, "Popen") as spawn,
                patch("psutil.Process") as observe,
                patch.object(
                    self.launcher,
                    "_write_json_atomic",
                    wraps=self.launcher._write_json_atomic,
                ) as write,
                patch.object(self.launcher, "_protect_runtime_path") as protect,
                patch.object(self.launcher, "_wait_ready") as ready,
                patch.object(os, "killpg") as kill_group,
            ):
                spawn.return_value.pid = 123
                observe.return_value.create_time.return_value = 10.0
                if stage == "observe":
                    observe.side_effect = error
                elif stage == "metadata":
                    write.side_effect = error
                elif stage == "permissions":
                    protect.side_effect = [None, error]
                else:
                    ready.side_effect = error
                with self.assertRaisesRegex(OSError, stage):
                    self.launcher._start_service(spec)
                self.assertTrue(spawn.call_args.kwargs["start_new_session"])
                kill_group.assert_called_once_with(123, self.launcher.signal.SIGKILL)
                spawn.return_value.wait.assert_called_once()
                self.assertFalse(spec.metadata_path.exists())

    def test_status_and_stop_when_no_service_is_running(self) -> None:
        with (
            patch.object(self.launcher, "_start_service") as start,
            patch.object(self.launcher, "_terminate_runtime_process") as terminate,
        ):
            self.assertEqual(self.launcher.workbench("status"), 0)
            self.assertEqual(self.launcher.workbench("stop"), 0)
            start.assert_not_called()
            terminate.assert_not_called()

    def test_rejects_foreign_or_invalid_releases(self) -> None:
        registration = self.launcher._registration()
        manifest = self.launcher.APP_ROOT / "install.json"
        for change in (
            {"project": "another-project"},
            {"release": "../another-project"},
            {"developmentSource": "/other/source"},
        ):
            with self.subTest(change=change):
                manifest.write_text(
                    json.dumps({**registration, **change}), encoding="utf-8"
                )
                with self.assertRaises(SystemExit):
                    self.launcher._require_venv_python()

    def test_runtime_metadata_rejects_creation_time_and_command_mismatches(
        self,
    ) -> None:
        import psutil

        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            recorded_command = (
                sys.executable,
                "-c",
                "import time; time.sleep(30)",
            )
            process = subprocess.Popen(  # noqa: S603
                recorded_command,
                cwd=self.launcher.REPOSITORY_ROOT,
            )
            try:
                observed = psutil.Process(process.pid)
                spec = self.launcher.ServiceSpec(
                    name="probe",
                    port=43210,
                    command=recorded_command,
                    command_identity="time.sleep",
                    cwd=self.launcher.REPOSITORY_ROOT,
                    environment={},
                    ready_url="http://127.0.0.1:43210/health",
                )
                payload = {
                    "argv": list(spec.command),
                    "commandIdentity": spec.command_identity,
                    "createTime": observed.create_time(),
                    "pid": process.pid,
                    "port": spec.port,
                }
                with patch.object(self.launcher, "RUNTIME_ROOT", runtime):
                    spec.metadata_path.write_text(json.dumps(payload), encoding="utf-8")
                    self.assertIsNotNone(
                        self.launcher._validated_runtime_process(
                            spec,
                            require_current_command=True,
                        )
                    )
                    payload["createTime"] = float(payload["createTime"]) - 1
                    spec.metadata_path.write_text(json.dumps(payload), encoding="utf-8")
                    self.assertIsNone(
                        self.launcher._validated_runtime_process(
                            spec,
                            require_current_command=True,
                        )
                    )
                    payload["createTime"] = observed.create_time()
                    payload["commandIdentity"] = "different-command"
                    spec.metadata_path.write_text(json.dumps(payload), encoding="utf-8")
                    self.assertIsNone(
                        self.launcher._validated_runtime_process(
                            spec,
                            require_current_command=True,
                        )
                    )
            finally:
                process.terminate()
                process.wait(timeout=5)

    def test_stop_uses_startup_metadata_after_launcher_command_changes(self) -> None:
        import psutil

        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            recorded_command = (
                sys.executable,
                "-c",
                "import time; time.sleep(30)",
            )
            process = subprocess.Popen(  # noqa: S603
                recorded_command,
                cwd=self.launcher.REPOSITORY_ROOT,
            )
            try:
                observed = psutil.Process(process.pid)
                spec = self.launcher.ServiceSpec(
                    name="probe",
                    port=43210,
                    command=(*recorded_command, "--new-launcher-command"),
                    command_identity="time.sleep",
                    cwd=self.launcher.REPOSITORY_ROOT,
                    environment={},
                    ready_url="http://127.0.0.1:43210/health",
                )
                payload = {
                    "argv": list(recorded_command),
                    "commandIdentity": spec.command_identity,
                    "createTime": observed.create_time(),
                    "jobName": None,
                    "pid": process.pid,
                    "port": spec.port,
                }
                with patch.object(self.launcher, "RUNTIME_ROOT", runtime):
                    spec.metadata_path.write_text(json.dumps(payload), encoding="utf-8")
                    self.launcher._stop_service(spec, quiet=True)

                self.assertIsNotNone(process.poll())
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)

    def test_retired_backend_metadata_identity_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            spec = self.launcher.ServiceSpec(
                name="backend",
                port=43210,
                command=(
                    sys.executable,
                    "-I",
                    "-B",
                    "-m",
                    "emperor_workbench",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "43210",
                ),
                command_identity="emperor_workbench",
                cwd=self.launcher.REPOSITORY_ROOT,
                environment={},
                ready_url="http://127.0.0.1:43210/health",
            )
            retired_command = (
                sys.executable,
                "-m",
                "emperor_workbench.launch",
                "--host",
                "127.0.0.1",
                "--port",
                "43210",
            )
            payload = {
                "argv": list(retired_command),
                "commandIdentity": "emperor_workbench.launch",
                "createTime": 123.0,
                "jobName": None,
                "pid": 456,
                "port": spec.port,
            }
            with patch.object(self.launcher, "RUNTIME_ROOT", runtime):
                spec.metadata_path.write_text(json.dumps(payload), encoding="utf-8")
                self.assertIsNone(
                    self.launcher._validated_runtime_process(
                        spec,
                        require_current_command=False,
                    )
                )

                payload["unexpected"] = True
                spec.metadata_path.write_text(json.dumps(payload), encoding="utf-8")
                self.assertIsNone(
                    self.launcher._validated_runtime_process(
                        spec,
                        require_current_command=False,
                    )
                )

    def test_readiness_requires_an_http_response(self) -> None:
        class RunningProcess:
            pid = 123

            @staticmethod
            def is_running() -> bool:
                return True

            @staticmethod
            def status() -> str:
                return "running"

        spec = self.launcher.ServiceSpec(
            name="probe",
            port=43210,
            command=("python",),
            command_identity="probe",
            cwd=self.launcher.REPOSITORY_ROOT,
            environment={},
            ready_url="http://127.0.0.1:43210/health",
        )
        with (
            patch.object(self.launcher, "_http_ready", return_value=False),
            self.assertRaisesRegex(SystemExit, "did not become HTTP-ready"),
        ):
            self.launcher._wait_ready(spec, RunningProcess(), timeout=0.001)

    def test_retired_pid_metadata_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            spec = self.launcher.ServiceSpec(
                name="backend",
                port=43210,
                command=(sys.executable, "-I", "-B", "-m", "emperor_workbench"),
                command_identity="emperor_workbench",
                cwd=self.launcher.REPOSITORY_ROOT,
                environment=os.environ.copy(),
                ready_url="http://127.0.0.1:43210/health",
            )
            retired_path = runtime / "backend.pid"
            retired_path.write_text("123\n", encoding="utf-8")
            with patch.object(self.launcher, "RUNTIME_ROOT", runtime):
                self.assertIsNone(
                    self.launcher._validated_runtime_process(
                        spec,
                        require_current_command=False,
                    )
                )
            self.assertEqual(retired_path.read_text(encoding="utf-8"), "123\n")


if __name__ == "__main__":
    unittest.main()
