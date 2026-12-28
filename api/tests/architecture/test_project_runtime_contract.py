"""Cross-check Workbench's source and browser contracts with installed Emperor."""

from __future__ import annotations

import ast
import json
import unittest
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[2]
PACKAGE = API_ROOT / "src" / "emperor_workbench"
WEB_API = API_ROOT.parent / "web" / "src" / "lib" / "api"


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


class ProjectRuntimeContractTests(unittest.TestCase):
    def test_api_uses_bounded_subprocess_inspection(self) -> None:
        bootstrap = _tree(PACKAGE / "api" / "_bootstrap.py")
        services = [
            node
            for node in ast.walk(bootstrap)
            if isinstance(node, ast.Call)
            and ast.unparse(node.func) == "InspectionService"
        ]
        self.assertTrue(services)
        for service in services:
            executor = service.args[0]
            self.assertIsInstance(executor, ast.Call)
            self.assertEqual(ast.unparse(executor.func), "SubprocessInspectionExecutor")
            limits = executor.args[0]
            self.assertIsInstance(limits, ast.Call)
            self.assertEqual(ast.unparse(limits.func), "InspectionWorkerLimits")
            settings = {kw.arg: ast.unparse(kw.value) for kw in limits.keywords}
            self.assertEqual(
                settings["memory_bytes"], "settings.inspection_memory_limit_bytes"
            )
            self.assertEqual(settings["cpu_count"], "settings.inspection_cpu_limit")
            self.assertEqual(
                settings["timeout_seconds"], "settings.inspection_timeout_seconds"
            )

        subprocess = (PACKAGE / "inspection" / "_subprocess.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("class SubprocessInspectionExecutor", subprocess)
        self.assertIn("self._limits.timeout_seconds", subprocess)
        self.assertIn("self._limits.memory_bytes", subprocess)

    def test_worker_inspects_the_selected_package_without_shape_tracing(self) -> None:
        worker = _tree(PACKAGE / "inspection" / "worker.py")
        self.assertIn(
            "selected_model_package.inspect",
            [
                ast.unparse(node.func)
                for node in ast.walk(worker)
                if isinstance(node, ast.Call)
            ],
        )
        self.assertEqual(
            [
                str(path.relative_to(API_ROOT))
                for path in sorted((API_ROOT / "src").rglob("*.py"))
                if "inspect_model_shapes" in path.read_text(encoding="utf-8")
            ],
            [],
        )

    def test_workbench_uses_record_specific_runtime_wire_codecs(self) -> None:
        unrestricted = []
        for path in sorted((API_ROOT / "src").rglob("*.py")):
            for node in ast.walk(_tree(path)):
                if (
                    isinstance(node, ast.ImportFrom)
                    and node.module in {"model_runtime.cli", "model_runtime.cli.wire"}
                    and any(alias.name in {"to_wire", "*"} for alias in node.names)
                ):
                    unrestricted.append(f"{path.relative_to(API_ROOT)}:{node.lineno}")
        self.assertEqual(unrestricted, [])

    def test_each_run_uses_its_own_presets_search_provenance(self) -> None:
        for module in ("_service.py", "_worker_acceptance.py"):
            with self.subTest(module=module):
                tree = _tree(PACKAGE / "run_plans" / module)
                searches = [
                    ast.unparse(node.value)
                    for node in ast.walk(tree)
                    if isinstance(node, ast.keyword) and node.arg == "search"
                ]
                self.assertNotIn("semantic_plan.search", searches)
                self.assertTrue(
                    any(
                        value.startswith("semantic_plan.search_for_preset(")
                        and value.endswith(".preset)")
                        for value in searches
                    ),
                    searches,
                )

    def test_web_progress_events_match_the_installed_runtime(self) -> None:
        from model_runtime.runs.progress import (
            MODEL_RUNTIME_PROGRESS_CONTEXT_FIELDS,
            MODEL_RUNTIME_PROGRESS_EVENT_FIELDS,
            MODEL_RUNTIME_PROGRESS_OPTIONAL_FIELDS,
        )

        manifest = WEB_API / "model-runtime-progress-events.json"
        expected = {
            "contextFields": list(MODEL_RUNTIME_PROGRESS_CONTEXT_FIELDS),
            "events": {
                event_type: {
                    "fields": list(fields),
                    "optionalFields": list(
                        MODEL_RUNTIME_PROGRESS_OPTIONAL_FIELDS[event_type]
                    ),
                }
                for event_type, fields in MODEL_RUNTIME_PROGRESS_EVENT_FIELDS.items()
            },
        }
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8")), expected)
        client = (WEB_API / "training-jobs.ts").read_text(encoding="utf-8")
        self.assertIn(
            f'import modelRuntimeProgressEvents from "./{manifest.name}";',
            client,
        )
        self.assertIn("Object.keys(modelRuntimeProgressEvents.events)", client)


if __name__ == "__main__":
    unittest.main()
