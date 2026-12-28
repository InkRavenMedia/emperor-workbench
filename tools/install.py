"""Build and install Workbench inside the current project’s apps/workbench/."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import launcher  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "api"
WEB = ROOT / "web"


def _npm(web: Path, *args: str, static: bool = False) -> None:
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise SystemExit(
            "Install Node.js 24 and npm with mise before building Workbench."
        )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("NEXT_PUBLIC_", "WORKBENCH_API_"))
    }
    environment["NEXT_TELEMETRY_DISABLED"] = "1"
    environment["WORKBENCH_STATIC_EXPORT"] = "1" if static else "0"
    subprocess.run([npm, *args], cwd=web, env=environment, check=True)


def _pip(*args: str) -> None:
    subprocess.run([sys.executable, "-I", "-B", "-m", "pip", *args], check=True)


def _copy_web(staging: Path) -> Path:
    web = staging / "web"
    web.mkdir()
    for name in (
        "package.json",
        "package-lock.json",
        "next.config.ts",
        "next-env.d.ts",
        "tsconfig.json",
        "postcss.config.js",
        "tailwind.config.ts",
        "eslint.config.mjs",
        "vitest.config.ts",
        "vitest.setup.ts",
    ):
        shutil.copy2(WEB / name, web / name)
    for name in ("app", "src", "tests", "scripts", "public"):
        if (WEB / name).is_dir():
            shutil.copytree(
                WEB / name,
                web / name,
                ignore=shutil.ignore_patterns(
                    "node_modules", ".env*", ".next", "coverage", "*.tsbuildinfo"
                ),
            )
    return web


def _copy_api(directory: Path) -> Path:
    api = directory / "api"
    api.mkdir()
    for name in ("LICENSE", "NOTICE", "MANIFEST.in", "pyproject.toml"):
        shutil.copy2(API / name, api / name)
    shutil.copy2(ROOT / "README.md", api / "README.md")
    shutil.copytree(
        API / "src/emperor_workbench",
        api / "src/emperor_workbench",
        ignore=shutil.ignore_patterns("__pycache__", "_static", "*.pyc", ".env*"),
    )
    return api


def build_wheel(staging: Path, constraint: Path) -> Path:
    web = _copy_web(staging)
    _npm(web, "ci", "--no-audit", "--no-fund")
    _npm(web, "run", "build", static=True)

    api = _copy_api(staging)
    package = api / "src" / "emperor_workbench"
    public = package / "_static"
    public.mkdir()
    export = web / "out"
    for name in ("index.html", "icon.svg"):
        shutil.copy2(export / name, public / name)
    for license_path in (WEB / "app/fonts").glob("*.OFL.txt"):
        shutil.copy2(license_path, public / license_path.name)
    shutil.copytree(export / "_next" / "static", public / "_next" / "static")
    _pip(
        "wheel",
        "--no-deps",
        "--build-constraint",
        str(constraint),
        "--wheel-dir",
        str(staging),
        str(api),
    )
    (wheel,) = staging.glob("emperor_workbench-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        bundled = set(archive.namelist())
        required = {
            "emperor_workbench/__main__.py",
            "emperor_workbench/api/__init__.py",
            "emperor_workbench/inspection/worker.py",
            "emperor_workbench/training_jobs/worker.py",
        }
        if not required <= bundled or any(
            not name.startswith("emperor_workbench/") and ".dist-info/" not in name
            for name in bundled
        ):
            raise SystemExit(
                "Workbench wheel has missing workers or unexpected packages."
            )
        for path in public.rglob("*"):
            if (
                path.is_file()
                and path.relative_to(api / "src").as_posix() not in bundled
            ):
                raise SystemExit(f"Missing packaged frontend asset: {path.name}")
    return wheel


def _build_release(directory: Path, host_site: Path, *, development: bool) -> None:
    """Install app packages, then expose the verified host for imports."""
    venv = directory / "venv"
    python = venv / launcher.PYTHON
    subprocess.run(
        [sys.executable, "-I", "-B", "-m", "venv", "--without-pip", str(venv)],
        check=True,
    )
    requirements = ROOT / "constraints/workbench.txt"
    builds = ROOT / "constraints/build.txt"
    with tempfile.TemporaryDirectory(
        prefix="build-", dir=launcher.APP_ROOT / "cache/tmp"
    ) as tmp:
        if development:
            # Work on an app-local copy: npm, Next and setuptools can write here
            # without changing the source checkout or referring back to it.
            web = _copy_web(directory)
            _npm(web, "ci", "--no-audit", "--no-fund")
            _copy_api(directory)
            app = ["--editable", str(directory / "api")]
        else:
            app = [str(build_wheel(Path(tmp), builds))]
        # The target has no bridge to Emperor yet. pip cannot uninstall or
        # replace any host distribution, nor resolve the unrelated public emperor.
        _pip(
            "--python",
            str(python),
            "install",
            "--no-deps",
            "--no-compile",
            "--only-binary=:all:",
            "--build-constraint",
            str(builds),
            "--requirement",
            str(requirements),
            *app,
        )
    site = Path(
        subprocess.check_output(
            [
                str(python),
                "-I",
                "-B",
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
            ],
            text=True,
        ).strip()
    )
    if not site.resolve().is_relative_to(venv):
        raise SystemExit("Workbench site-packages escaped its environment.")
    # Plain absolute paths only. Never process the host's .pth files in the app.
    paths = (launcher.REPOSITORY_ROOT / "src", host_site)
    if any("\n" in str(path) or "\r" in str(path) for path in paths):
        raise SystemExit("Unsupported newline in project path.")
    (site / "emperor_host.pth").write_text(
        "".join(f"{path}\n" for path in paths), encoding="utf-8"
    )
    _pip("--python", str(python), "check")
    probe = """
from importlib.util import find_spec
from pathlib import Path
import sys
import fastapi, filelock, psutil, uvicorn
root = Path(sys.argv[1])
for name in ("emperor_workbench", "fastapi", "uvicorn", "filelock", "psutil"):
    if not Path(find_spec(name).origin).resolve().is_relative_to(root):
        raise SystemExit(f"Non-local Workbench package: {name}")
for name in ("emperor", "model_runtime", "models"):
    expected = Path.cwd() / 'src' / name / '__init__.py'
    if Path(find_spec(name).origin).resolve() != expected:
        raise SystemExit(f"Foreign model project: {name}")
torch = Path(find_spec("torch").origin).resolve()
if not torch.is_relative_to(Path.cwd() / "torchenv"):
    raise SystemExit("Expected the existing project PyTorch installation.")
"""
    subprocess.run([str(python), "-I", "-B", "-c", probe, str(directory)], check=True)


def _clone_commit(app: Path) -> str:
    """Accept only a clean main checkout staged by the project's install task."""
    staging = ROOT.parent
    if (
        staging.parent != app
        or not staging.name.startswith(".install-")
        or ROOT.name != "source"
        or not (ROOT / ".git").is_dir()
        or (ROOT / ".git").is_symlink()
    ):
        raise SystemExit("Expected a fresh Workbench clone in the install directory.")

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), *args], text=True
        ).strip()

    expected = "https://github.com/InkRavenMedia/emperor-workbench.git"
    commit = git("rev-parse", "HEAD")
    if (
        Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT
        or git("remote", "get-url", "origin") != expected
        or git("branch", "--show-current") != "main"
        or git("rev-parse", "refs/remotes/origin/main") != commit
        or git("status", "--porcelain", "--ignored")
    ):
        raise SystemExit("Expected a clean Workbench clone of origin/main.")
    return commit


def _publish(
    directory: Path, *, development: bool, source_commit: str | None = None
) -> None:
    root = launcher.APP_ROOT
    files = (
        "_emperor_windows_jobs.py",
        "verify_installation.py",
        "launcher.py",
        "run",
        "run.cmd",
    )
    # Prepare the complete launcher before switching the active release.
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        staging = Path(tmp)
        previous = staging / "previous"
        previous.mkdir()
        for filename in files:
            launcher._reject_runtime_link(root / filename)
            path = staging / filename
            shutil.copyfile(ROOT / "tools" / filename, path)
            path.chmod(0o700 if filename == "run" else 0o600)
        registration = {
            "project": str(launcher.REPOSITORY_ROOT),
            "release": directory.name,
            "developmentSource": str(directory) if development else None,
        }
        if source_commit is not None:
            # Only the disposable clone may move. Never update a previous release
            # or a manually selected source checkout in place.
            ROOT.rename(directory / "source")
            registration["sourceCommit"] = source_commit
        launcher._write_json_atomic(staging / "install.json", registration)
        replaced: list[str] = []
        try:
            for filename in files:
                target = root / filename
                if target.exists():
                    shutil.copy2(target, previous / filename)
                os.replace(staging / filename, target)
                replaced.append(filename)
            os.replace(staging / "install.json", root / "install.json")
        except BaseException:
            for filename in reversed(replaced):
                if (previous / filename).exists():
                    os.replace(previous / filename, root / filename)
                else:
                    (root / filename).unlink(missing_ok=True)
            raise


def _check_stopped() -> None:
    launcher._reject_runtime_link(launcher.RUNTIME_ROOT)
    config = launcher._registration()
    source = config.get("developmentSource")
    development = Path(source) if source else None
    if not any(
        (launcher.RUNTIME_ROOT / f"{service}.json").exists()
        for service in ("backend", "frontend")
    ):
        return
    for spec in launcher.service_specs(development):
        recorded = launcher._recorded_spec(spec, starting=False)
        if launcher._validated_runtime_process(recorded, require_current_command=False):
            raise SystemExit(
                f"Stop Workbench with {launcher.COMMAND} stop before reinstalling."
            )


def install(*, development: bool, from_git: bool = False) -> None:
    if from_git and development:
        raise SystemExit("Use a local checkout for development mode.")
    project = launcher.REPOSITORY_ROOT
    host = project / "torchenv" / launcher.PYTHON
    site = launcher.check_host()
    if Path(sys.prefix).resolve() != project / "torchenv":
        # Use the host pip as a build tool, always targeting a new private venv.
        command = [str(host), "-I", "-B", str(Path(__file__).resolve()), *sys.argv[1:]]
        raise SystemExit(subprocess.run(command, cwd=project, check=False).returncode)
    from filelock import FileLock

    root = launcher.APP_ROOT
    for path in (
        root.parent,
        root,
        root / "install.json",
        root / "releases",
        root / "launcher.lock",
    ):
        launcher._reject_runtime_link(path)
    commit = _clone_commit(root) if from_git else None
    registered = (root / "install.json").is_file()
    if registered:
        launcher._registration()
    elif root.exists():
        allowed = {ROOT.parent} if from_git else set()
        if not root.is_dir() or set(root.iterdir()) != allowed:
            raise SystemExit(f"Refusing to overwrite an unrecognized directory: {root}")
    new_parent = not root.parent.exists()
    new_root = not root.exists()
    root.mkdir(parents=True, mode=0o700, exist_ok=not new_root)
    try:
        # Everything generated by the build, including pip/npm scratch files,
        # lives under the application. Do not inherit a pip destination.
        environment = launcher.cache_environment()
        Path(environment["TMPDIR"]).mkdir(mode=0o700, parents=True, exist_ok=True)
        environment["PIP_CONFIG_FILE"] = os.devnull
        for key in (
            "PIP_TARGET",
            "PIP_PREFIX",
            "PIP_USER",
            "PIP_ROOT",
            "PIP_CONSTRAINT",
            "PIP_BUILD_CONSTRAINT",
            "PIP_REQUIREMENT",
        ):
            environment.pop(key, None)
        os.environ.clear()
        os.environ.update(environment)
        tempfile.tempdir = str(root / "cache/tmp")
        with FileLock(str(root / "launcher.lock"), timeout=30):
            if (root / "install.json").exists():
                _check_stopped()
            directory = root / "releases" / uuid.uuid4().hex
            directory.mkdir(mode=0o700, parents=True)
            try:
                _build_release(directory, site, development=development)
                _publish(directory, development=development, source_commit=commit)
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise
    except BaseException:
        if not registered and not (root / "install.json").exists():
            # Never recursively remove the app root or any user state.
            shutil.rmtree(root / "cache", ignore_errors=True)
            (root / "launcher.lock").unlink(missing_ok=True)
            releases = root / "releases"
            if releases.is_dir() and not any(releases.iterdir()):
                releases.rmdir()
            if not any(root.iterdir()):
                root.rmdir()
        if new_parent and root.parent.is_dir() and not any(root.parent.iterdir()):
            root.parent.rmdir()
        raise
    print(f"Installed Workbench in {root}. Run these commands from {project}.")
    for action in ("start", "status", "stop"):
        print(f"  {launcher.COMMAND} {action}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--development", action="store_true")
    parser.add_argument("--from-git", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    install(development=args.development, from_git=args.from_git)
