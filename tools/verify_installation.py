"""Exercise the installed Workbench without opening project logs or running training."""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from torch.utils.tensorboard import SummaryWriter


def verify(project: Path, temporary: Path) -> None:
    app = project / "apps/workbench"
    registration = json.loads((app / "install.json").read_text(encoding="utf-8"))
    if (
        registration["developmentSource"]
        or Path(sys.prefix).resolve()
        != app / "releases" / registration["release"] / "venv"
    ):
        raise SystemExit("Verification requires a packaged Workbench installation.")
    distribution = importlib.metadata.distribution("emperor-workbench")
    assert any(
        entry.name == "emperor-workbench"
        and entry.value == "emperor_workbench.cli:main"
        for entry in distribution.entry_points
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    fixture = (
        temporary
        / "logs/smoke/linears/linear/BASELINE/Mnist/test_20260601_010203/version_0"
    )
    with SummaryWriter(str(fixture)) as writer:
        writer.add_scalar("train/loss", 0.5, 1)
    (fixture / "hparams.yaml").write_text("batch_size: 4\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("WORKBENCH_")}
    env.update(
        {
            "WORKBENCH_RUNTIME_ROOT": str(temporary / "private"),
            "WORKBENCH_API_LOGS_ROOT": str(temporary / "logs"),
            "WORKBENCH_API_SNAPSHOTS_ROOT": str(temporary / "snapshots"),
            "WORKBENCH_API_STATE_ROOT": str(temporary / "state"),
            "WORKBENCH_API_ALLOW_LOG_IMPORTS": "false",
            "WORKBENCH_API_ALLOW_UNSAFE_LOCAL_MUTATIONS": "false",
            "WORKBENCH_BACKEND_PORT": str(port),
            "WORKBENCH_SOURCE": str(temporary / "absent"),
            "EMPEROR_PROJECT_ADAPTER_COMMAND": "do-not-use-a-foreign-adapter",
        }
    )

    def launch(action: str) -> str:
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(app / "launcher.py"),
                action,
            ],
            env=env,
            cwd=project,
            check=True,
            stdout=subprocess.PIPE,
            text=True,
        )
        print(result.stdout.strip(), flush=True)
        return result.stdout

    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path: str, data: dict | None = None) -> bytes:
        url = f"http://127.0.0.1:{port}{path}"
        req = urllib.request.Request(
            url,
            data=json.dumps(data).encode() if data is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with client.open(req, timeout=90) as response:
            assert response.url == url and response.status == 200
            return response.read()

    # Never stop an already running app when the test start is rejected.
    launch("start")
    try:
        assert "running" in launch("status")
        assert json.loads(request("/health"))["status"] == "ok"
        html = request("/?workspace=logs").decode()
        assets = set(re.findall(r'(?:src|href)="(/_next/static/[^"]+)"', html))
        assert assets and all(request(path) for path in assets)
        assert request("/icon.svg")
        for path in (
            "/apps/workbench/runtime/backend.json",
            "/pyproject.toml",
            "/_next/static/../index.html",
            "/apps/workbench/install.json",
        ):
            try:
                request(path)
            except urllib.error.HTTPError as error:
                assert error.code == 404
            else:
                raise RuntimeError(f"Unexpected public file {path}")
        models = json.loads(request("/models"))
        assert "linears" in json.dumps(models)
        target = {"modelType": "linears", "model": "linear", "preset": "baseline"}
        graph = json.loads(request("/inspect", target))
        assert graph["nodes"] and graph["parameterCount"] > 0
        assert all(graph[key].lower() == value for key, value in target.items())
        experiments = json.loads(request("/logs/experiments"))["experiments"]
        assert [(x["experiment"], x["runCount"]) for x in experiments] == [("smoke", 1)]
        assert json.loads(request("/logs/runs"))["total"] == 1
        assert not json.loads(request("/config-snapshots/library"))["snapshots"]
        print(
            f"Verified {len(assets)} UI assets, private paths, model catalog, "
            f"{len(graph['nodes'])} graph nodes, one temporary run and empty snapshots."
        )
    except urllib.error.HTTPError as exc:
        print(exc.url, exc.read()[:512], file=sys.stderr)
        raise
    finally:
        launch("stop")
    assert "stopped" in launch("status")
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", port)) != 0
