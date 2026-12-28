"""Regression cases for the standalone Workbench packaging contract."""

from __future__ import annotations

import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

from tools import verify_distribution as verify


class DistributionChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        cls.wheel, cls.sdist = verify.build_api(cls.root)
        with zipfile.ZipFile(cls.wheel) as archive:
            cls.files = {name: archive.read(name) for name in archive.namelist()}
        cls.info = next(
            name.removesuffix("METADATA")
            for name in cls.files
            if name.endswith(".dist-info/METADATA")
        )

    def assert_rejected(self, changes: dict[str, bytes | None], reason: str) -> None:
        path = self.root / "invalid.whl"
        with zipfile.ZipFile(path, "w") as archive:
            for name, value in (self.files | changes).items():
                if value is not None:
                    archive.writestr(name, value)
        with self.assertRaisesRegex(verify.VerificationError, reason):
            verify.verify_wheel(path, ui=False)

    def test_api_metadata_files_exist_in_checkout(self) -> None:
        with (verify.API / "pyproject.toml").open("rb") as stream:
            project = tomllib.load(stream)["project"]
        readme = project.get("readme")
        if isinstance(readme, dict):
            readme = readme.get("file")
        if readme:
            self.assertTrue((verify.API / readme).is_file(), readme)
        for name in project["license-files"]:
            self.assertTrue((verify.API / name).is_file(), name)

    def test_api_round_trip(self) -> None:
        verify.verify_sdist(self.sdist)
        verify.verify_wheel(self.wheel, ui=False)

    def test_worker_targets_must_survive_packaging(self) -> None:
        for name in sorted(verify.MODULES):
            with self.subTest(member=name):
                self.assert_rejected({name: None}, "Missing members")

    def test_no_aliases_or_foreign_sources(self) -> None:
        for name, error in (
            ("emperor_workbench/launch.py", "Retired launcher"),
            ("models/catalog.py", "Unexpected wheel"),
            ("emperor_workbench/test_app.py", "Test in package"),
            ("emperor_workbench/_static/index.html", "Unexpected frontend"),
        ):
            with self.subTest(member=name):
                self.assert_rejected({name: b""}, error)
        for name in ("web/package.json", "src/emperor_workbench/launch.py"):
            with self.subTest(member=name), self.assertRaises(verify.VerificationError):
                verify.verify_members(verify.SDIST | {name}, source=True)

    def test_console_target_and_license(self) -> None:
        entries = self.info + "entry_points.txt"
        self.assert_rejected(
            {entries: self.files[entries].replace(b".cli:main", b".launch:main")},
            "Wrong console scripts",
        )
        self.assert_rejected({self.info + "licenses/NOTICE": b"wrong"}, "Wrong wheel")

    def test_dependencies_include_markers_extras_and_versions(self) -> None:
        metadata = self.files[self.info + "METADATA"]
        for original, wrong in (
            (b"PyYAML", b"unrelated"),
            (b"uvicorn[standard]", b"uvicorn"),
            (b"sys_platform", b"os_name"),
            (b"pytest<10", b"pytest<11"),
        ):
            with self.subTest(requirement=original):
                self.assertIn(original, metadata)
                with self.assertRaisesRegex(verify.VerificationError, "dependencies"):
                    verify.verify_metadata(metadata.replace(original, wrong))

    def test_undeclared_imports_are_rejected(self) -> None:
        self.assert_rejected(
            {"emperor_workbench/cli.py": b"import unexpected_runtime_dependency"},
            "Undeclared",
        )
