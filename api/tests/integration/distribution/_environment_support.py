from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import chdir, contextmanager
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[4] / "tools"
REQUIRED_BACKEND_TEST_MODULES = (
    ("torch", "torch"),
    ("fastapi", "fastapi"),
    ("tensorboard", "tensorboard"),
    ("pydantic", "pydantic"),
    ("pydantic-settings", "pydantic_settings"),
    ("httpx", "httpx"),
    ("lightning", "lightning.pytorch"),
    ("ruff", "ruff"),
    ("filelock", "filelock"),
    ("psutil", "psutil"),
)


def load_tool(name: str):
    path = TOOLS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_workbench_test_{name}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot import Workbench tool: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with patch.object(sys, "path", [str(TOOLS), *sys.path]):
        spec.loader.exec_module(module)
    return module


@contextmanager
def launcher_fixture(**overrides: str) -> Iterator:
    """Load the app launcher with only a disposable project and runtime."""
    with tempfile.TemporaryDirectory() as temporary:
        project = Path(temporary).resolve()
        app = project / "apps" / "workbench"
        runtime = app / "runtime"
        release = app / "releases" / ("a" * 32)
        python = (
            release
            / "venv"
            / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        )
        python.parent.mkdir(parents=True)
        python.touch()
        (release / "web").mkdir()
        runtime.mkdir()
        (app / "install.json").write_text(
            json.dumps(
                {
                    "project": str(project),
                    "release": release.name,
                    "developmentSource": None,
                }
            ),
            encoding="utf-8",
        )
        with patch.dict(os.environ, overrides, clear=True), chdir(project):
            launcher = load_tool("launcher")
            with patch.object(launcher, "resolve_executable", return_value="node"):
                yield launcher
