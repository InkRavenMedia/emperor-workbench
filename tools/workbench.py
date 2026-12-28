"""Run a Workbench command from this checkout for one selected Emperor project."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def project_root() -> Path:
    configured = os.environ.get("EMPEROR_PROJECT_ROOT")
    if configured is not None:
        if not configured.strip():
            raise SystemExit("EMPEROR_PROJECT_ROOT must not be empty.")
        project = (ROOT / Path(configured).expanduser()).resolve()
    elif ROOT.name.endswith("_workbench") and ROOT.name.removesuffix("_workbench"):
        project = ROOT.with_name(ROOT.name.removesuffix("_workbench")).resolve()
    else:
        raise SystemExit("Set EMPEROR_PROJECT_ROOT to the target Emperor checkout.")
    manifest = project / "pyproject.toml"
    if (
        project == ROOT
        or not manifest.is_file()
        or tomllib.loads(manifest.read_text(encoding="utf-8"))
        .get("project", {})
        .get("name")
        != "emperor"
    ):
        raise SystemExit(f"No Emperor project at {project}. Set EMPEROR_PROJECT_ROOT.")
    return project


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("install", "install-dev", "start", "status", "stop", "dev", "verify"),
    )
    action = parser.parse_args().action
    project = project_root()
    if action in {"install", "install-dev"}:
        command = [str(ROOT / "tools/install.py")]
        if action == "install-dev":
            command.append("--development")
    else:
        launcher = project / "apps/workbench/launcher.py"
        if not launcher.is_file():
            raise SystemExit(f"Run mise run workbench:install for {project} first.")
        command = [str(launcher), action]
    return subprocess.run(
        [sys.executable, "-I", "-B", *command], cwd=project, check=False
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
