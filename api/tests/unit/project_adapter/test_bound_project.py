from __future__ import annotations

import os
import sysconfig
import unittest
import venv
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from emperor_workbench.project_adapter import ProjectAdapterClient


class BoundProjectAdapterTests(unittest.TestCase):
    def test_adapter_runs_only_in_the_bound_project_environment(self) -> None:
        with TemporaryDirectory() as temporary, chdir(temporary):
            root = Path.cwd()
            host = root / "torchenv"
            app = root / "apps/workbench"
            cache = app / "runtime/cache"
            tmp = app / "runtime/tmp"
            cache.mkdir(parents=True)
            tmp.mkdir()
            env = {
                "WORKBENCH_PROJECT_ROOT": str(root),
                "WORKBENCH_API_TOKEN": "api-secret",
                "EMPEROR_PROJECT_ADAPTER_COMMAND": "wrong-adapter",
                "PYTHONPATH": str(root / "unrelated-project"),
                "PYTHONDONTWRITEBYTECODE": "0",
                "VIRTUAL_ENV": str(app / "releases/one/venv"),
                "XDG_CACHE_HOME": str(cache),
                "TEMP": str(tmp),
                "TMP": str(tmp),
                "TMPDIR": str(tmp),
            }
            with patch.dict(os.environ, env):
                with self.assertRaisesRegex(RuntimeError, "does not match"):
                    ProjectAdapterClient()

            def find_module(name: str) -> SimpleNamespace:
                return SimpleNamespace(origin=root / "src" / name / "__init__.py")

            with (
                patch.dict(os.environ, env),
                patch("importlib.util.find_spec", side_effect=find_module),
            ):
                with self.assertRaisesRegex(RuntimeError, "torchenv"):
                    ProjectAdapterClient()

            # An isolated host with no third-party installs and a tiny wire
            # responder exercises actual interpreter selection and inheritance.
            venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(host)
            scripts = host / ("Scripts" if os.name == "nt" else "bin")
            python = scripts / ("python.exe" if os.name == "nt" else "python")
            packages = Path(sysconfig.get_path("purelib", vars={"base": str(host)}))
            self.assertTrue(packages.is_relative_to(host))
            (packages / "project.pth").write_text(str(root / "src") + "\n")
            models = root / "src/models"
            models.mkdir(parents=True)
            (models / "__init__.py").touch()
            (models / "adapter_cli.py").write_text(
                """
import json, os, subprocess, sys, tempfile
for request in sys.stdin:
    data = json.loads(request)
    child = subprocess.check_output(
        ["python", "-c", "import models, sys; print(sys.prefix)"], text=True
    ).strip()
    result = {
        "prefix": sys.prefix,
        "child": child,
        "venv": os.environ["VIRTUAL_ENV"],
        "tmp": tempfile.gettempdir(),
        "cache": os.environ["XDG_CACHE_HOME"],
        "flags": [sys.flags.isolated, sys.flags.dont_write_bytecode],
        "leaks": [key for key in ("WORKBENCH_API_TOKEN", "PYTHONPATH",
            "EMPEROR_PROJECT_ADAPTER_COMMAND") if key in os.environ],
    }
    envelope = {"version": data["version"], "ok": True, "result": result}
    print(json.dumps(envelope), flush=True)
""",
                encoding="utf-8",
            )
            before = set(host.rglob("*"))
            for persistent in (False, True):
                with (
                    self.subTest(persistent=persistent),
                    patch.dict(os.environ, env),
                    patch("importlib.util.find_spec", side_effect=find_module),
                    ProjectAdapterClient(persistent=persistent) as client,
                ):
                    self.assertEqual(
                        client.command,
                        (str(python), "-I", "-B", "-m", "models.adapter_cli"),
                    )
                    result = client.call("catalog")
                    self.assertEqual(result["flags"], [1, 1])
                    self.assertEqual(result["leaks"], [])
                    for key in ("prefix", "child", "venv"):
                        self.assertEqual(Path(result[key]), host)
                    self.assertEqual(Path(result["tmp"]), tmp)
                    self.assertEqual(Path(result["cache"]), cache)
                    self.assertEqual(set(host.rglob("*")), before)
                    self.assertFalse((models / "__pycache__").exists())
