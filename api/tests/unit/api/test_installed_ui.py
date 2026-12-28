from __future__ import annotations

import os
import unittest
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from emperor_workbench.api import create_app
from emperor_workbench.settings import WorkbenchApiSettings
from tests.support import lifespan_client


class InstalledWorkbenchTests(unittest.IsolatedAsyncioTestCase):
    async def test_ui_is_static_and_api_keeps_security_boundaries(self) -> None:
        with TemporaryDirectory() as temporary, chdir(temporary):
            root = Path.cwd()
            public = root / "_static"
            chunks = public / "_next" / "static" / "chunks"
            chunks.mkdir(parents=True)
            (public / "index.html").write_text("Workbench")
            (public / "icon.svg").write_text("<svg/>")
            (chunks / "page.js").write_text("app()")
            (chunks / "page.js.map").write_text("private")
            (public / "private.txt").write_text("private")
            (root / "settings.py").write_text("private")
            with (
                patch.dict(
                    os.environ,
                    {
                        "WORKBENCH_STATIC_EXPORT": "1",
                        "WORKBENCH_PROJECT_ROOT": str(root),
                    },
                ),
                patch("emperor_workbench.api._static_ui._PUBLIC_ROOT", public),
            ):
                settings = WorkbenchApiSettings(
                    auth_mode="bearer",
                    token="test-token",
                    allow_unsafe_local_mutations=True,
                )
                self.assertEqual(settings.cors_origins, [])
                app = create_app(settings, project_adapter=Mock())

            self.assertNotIn("/", app.openapi()["paths"])
            async with lifespan_client(
                app, base_url="http://127.0.0.1:41233"
            ) as client:
                self.assertTrue((Path(settings.state_root) / "training-jobs").is_dir())
                page = await client.get("/?workspace=logs")
                self.assertEqual(page.text, "Workbench")
                self.assertEqual(page.headers["cache-control"], "no-store")
                self.assertEqual((await client.head("/")).status_code, 200)
                self.assertEqual((await client.get("/icon.svg?icon")).text, "<svg/>")
                script = await client.get("/_next/static/chunks/page.js")
                self.assertEqual(script.text, "app()")
                self.assertEqual((await client.get("/health")).status_code, 200)
                self.assertEqual((await client.get("/models")).status_code, 401)
                self.assertEqual((await client.post("/")).status_code, 405)
                # Same-origin requests reach the idempotency guard. Foreign
                # requests are rejected earlier by the origin policy.
                for origin, expected in (
                    ("http://127.0.0.1:41233", 428),
                    ("http://localhost:9000", 403),
                ):
                    response = await client.post(
                        "/config-snapshots",
                        json={},
                        headers={
                            "origin": origin,
                            "authorization": "Bearer test-token",
                        },
                    )
                    self.assertEqual(response.status_code, expected, response.text)
                host = await client.get("/", headers={"host": "untrusted.example"})
                self.assertEqual(host.status_code, 400)
                for path in (
                    "/settings.py",
                    "/.runtime/workbench/state",
                    "/private.txt",
                    "/_next/static/chunks/page.js.map",
                    "/_next/static/%2e%2e/%2e%2e/private.txt",
                    "/_next/static/%2e%2e%5cprivate.txt",
                    "/invalid-api-endpoint",
                ):
                    self.assertEqual((await client.get(path)).status_code, 404, path)

    def test_ui_requires_bound_project_and_packaged_assets(self) -> None:
        with (
            TemporaryDirectory() as temporary,
            chdir(temporary),
            patch.dict(os.environ, {"WORKBENCH_STATIC_EXPORT": "1"}),
            patch("emperor_workbench.api._static_ui._PUBLIC_ROOT", Path.cwd()),
        ):
            os.environ.pop("WORKBENCH_PROJECT_ROOT", None)
            with self.assertRaisesRegex(RuntimeError, "WORKBENCH_PROJECT_ROOT"):
                create_app(WorkbenchApiSettings())
            os.environ["WORKBENCH_PROJECT_ROOT"] = str(Path.cwd())
            with self.assertRaisesRegex(RuntimeError, "workbench:install"):
                create_app(WorkbenchApiSettings())
