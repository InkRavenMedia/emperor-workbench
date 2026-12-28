"""Offline checks for installing a freshly fetched Workbench checkout."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from tools import install

ORIGIN = "https://github.com/InkRavenMedia/emperor-workbench.git"


def git(directory: Path, *args: str, data: bytes | None = None) -> str:
    result = subprocess.run(
        ["git", *args], cwd=directory, input=data, stdout=subprocess.PIPE, check=True
    )
    return result.stdout.decode().strip()


class GitInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(chdir(project))
        self.enterContext(patch.dict(os.environ))
        for key in list(os.environ):
            if key.startswith("GIT_"):
                del os.environ[key]
        os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.enterContext(patch.object(tempfile, "tempdir", tempfile.tempdir))
        self.enterContext(patch.object(sys, "prefix", str(project / "torchenv")))
        self.app = project / "apps/workbench"
        self.app.mkdir(parents=True)
        self.enterContext(
            patch.multiple(
                install.launcher,
                REPOSITORY_ROOT=project,
                APP_ROOT=self.app,
                RUNTIME_ROOT=self.app / "runtime",
                DATA_ROOT=self.app / "runtime",
            )
        )
        self.enterContext(
            patch.object(install.launcher, "check_host", return_value=project / "site")
        )
        self.build = self.enterContext(patch.object(install, "_build_release"))
        self.source = self.checkout()

    def checkout(self) -> Path:
        staging = Path(tempfile.mkdtemp(prefix=".install-", dir=self.app))
        source = staging / "source"
        source.mkdir()
        git(source, "init", "--quiet", "--initial-branch=main")
        git(source, "remote", "add", "origin", ORIGIN)
        # Import two synthetic revisions, with no network or developer Git identity.
        revision = (
            b"commit refs/heads/main\n"
            b"committer Fixture <fixture@example.invalid> 1700000000 +0000\n"
            b"data 4\ntest\n"
        )
        files = (
            "install.py",
            "launcher.py",
            "verify_installation.py",
            "_emperor_windows_jobs.py",
            "run",
            "run.cmd",
        )
        contents = "".join(
            f"M 100644 inline tools/{name}\ndata 7\nfixture\n" for name in files
        )
        git(
            source,
            "fast-import",
            "--quiet",
            data=revision + revision + contents.encode(),
        )
        git(source, "read-tree", "HEAD")
        git(source, "checkout-index", "--all")
        git(source, "update-ref", "refs/remotes/origin/main", "HEAD")
        return source

    def run_install(self, *, development: bool = False) -> None:
        with patch.object(install, "ROOT", self.source):
            install.install(development=development, from_git=True)

    def publish(self) -> Path:
        commit = git(self.source, "rev-parse", "HEAD")
        self.run_install()
        self.assertFalse(self.source.exists())
        record = json.loads((self.app / "install.json").read_text(encoding="utf-8"))
        self.assertEqual(record["sourceCommit"], commit)
        self.assertIsNone(record["developmentSource"])
        saved = self.app / "releases" / record["release"] / "source"
        self.assertEqual(git(saved, "rev-parse", "HEAD"), commit)
        self.assertEqual(git(saved, "remote", "get-url", "origin"), ORIGIN)
        self.assertTrue((self.app / "run").is_file())
        return saved

    def test_reinstall_keeps_the_previous_checkout_and_its_edits(self) -> None:
        original = self.publish()
        edited = original / "tools/run"
        edited.write_bytes(b"local edit")
        self.source = self.checkout()
        replacement = self.publish()
        self.assertNotEqual(original, replacement)
        self.assertEqual(edited.read_bytes(), b"local edit")
        self.assertEqual((replacement / "tools/run").read_bytes(), b"fixture")

    def test_failed_upgrade_keeps_the_registered_release(self) -> None:
        original = self.publish()
        registration = self.app / "install.json"
        previous = registration.read_bytes()
        self.source = self.checkout()
        self.build.side_effect = RuntimeError("failed upgrade")
        with self.assertRaisesRegex(RuntimeError, "failed upgrade"):
            self.run_install()
        self.assertEqual(registration.read_bytes(), previous)
        self.assertEqual(list((self.app / "releases").iterdir()), [original.parent])
        self.assertTrue((original / "tools/run").is_file())

    def assert_rejected(self, *, development: bool = False) -> None:
        with self.assertRaises(SystemExit):
            self.run_install(development=development)
        self.build.assert_not_called()
        self.assertFalse((self.app / "install.json").exists())
        self.assertTrue((self.source / "tools/install.py").is_file())

    def test_wrong_origin(self) -> None:
        git(self.source, "remote", "set-url", "origin", ORIGIN + ".other")
        self.assert_rejected()

    def test_wrong_branch_at_the_same_commit(self) -> None:
        git(self.source, "branch", "-m", "other")
        self.assert_rejected()

    def test_local_main_differs_from_origin_main(self) -> None:
        git(self.source, "update-ref", "refs/remotes/origin/main", "HEAD^")
        self.assert_rejected()

    def test_tracked_edit(self) -> None:
        (self.source / "tools/run").write_bytes(b"edit")
        self.assert_rejected()

    def test_untracked_file(self) -> None:
        (self.source / "tools/extra.py").touch()
        self.assert_rejected()

    def test_ignored_file(self) -> None:
        exclude = self.source / ".git/info/exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_bytes(b"tools/extra.py\n")
        (self.source / "tools/extra.py").touch()
        self.assert_rejected()

    def test_checkout_outside_bootstrap_directory(self) -> None:
        unexpected = self.source.parent.rename(self.app / "unrelated")
        self.source = unexpected / "source"
        self.assert_rejected()

    def test_development_is_a_separate_install_mode(self) -> None:
        self.assert_rejected(development=True)

    def test_unrecognized_app_contents_are_preserved(self) -> None:
        unknown = self.app / "run"
        unknown.write_bytes(b"existing file")
        self.assert_rejected()
        self.assertEqual(unknown.read_bytes(), b"existing file")

    def test_first_build_failure_leaves_only_bootstrap_staging(self) -> None:
        self.build.side_effect = RuntimeError("failed build")
        with self.assertRaisesRegex(RuntimeError, "failed build"):
            self.run_install()
        self.assertEqual(list(self.app.iterdir()), [self.source.parent])
