"""Build and inspect Workbench artifacts without installing or importing the app."""

from __future__ import annotations

import argparse
import ast
import configparser
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from collections import Counter
from email.parser import BytesParser
from pathlib import Path, PurePosixPath

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "api"
PACKAGE = "emperor_workbench"
STATIC = f"{PACKAGE}/_static/"
SCRIPTS = {"emperor-workbench": "emperor_workbench.cli:main"}
LEGAL = ("LICENSE", "NOTICE")
RUNTIME = (
    "emperor>=0.1,<0.2",
    "fastapi>=0.139,<0.140",
    "pydantic>=2.7,<3",
    "pydantic-settings>=2.14.2,<3",
    "PyYAML>=6,<7",
    "starlette>=1.3,<1.4",
    "tensorboard",
    "torch",
    "typing-extensions>=4.8,<5",
    "uvicorn[standard]>=0.51,<0.52",
    "pywin32>=311; sys_platform == 'win32'",
)
DEV = ("httpx>=0.28,<0.29", "psutil>=7,<8", "pytest>=9,<10", "ruff>=0.8,<0.14")
IMPORTS = {
    "model_runtime",
    "fastapi",
    "pydantic",
    "pydantic_settings",
    "yaml",
    "starlette",
    "tensorboard",
    "torch",
    "typing_extensions",
    "uvicorn",
    "ntsecuritycon",
    "pywintypes",
    "win32api",
    "win32con",
    "win32event",
    "win32file",
    "win32job",
    "win32process",
    "win32security",
}
MODULES = {
    f"{PACKAGE}/{name}.py"
    for name in (
        "__init__",
        "__main__",
        "cli",
        "api/__init__",
        "api/_static_ui",
        "inspection/__init__",
        "inspection/worker",
        "training_jobs/__init__",
        "training_jobs/worker",
        "training_jobs/cgroup_worker",
        "project_adapter/__init__",
    )
}
SDIST = {
    "MANIFEST.in",
    "README.md",
    "pyproject.toml",
    "PKG-INFO",
    *LEGAL,
    "tests/__init__.py",
    "tests/e2e/browser_performance_server.py",
    "tests/e2e/contract_server.py",
    "tests/fixtures/inspection_contract_v1.json",
    "tests/support/http.py",
    "tests/support/inspection.py",
    "tests/support/model_packages.py",
    "tests/support/training_jobs.py",
    *(f"src/{name}" for name in MODULES),
}


class VerificationError(ValueError):
    """The built artifact violates the Workbench package contract."""


def require(ok: bool, message: str) -> None:
    if not ok:
        raise VerificationError(message)


def verify_metadata(raw: bytes) -> None:
    metadata = BytesParser().parsebytes(raw, headersonly=True)
    require(metadata["Name"] == "emperor-workbench", "Wrong distribution name")
    require(metadata["License-Expression"] == "MIT", "Wrong license expression")
    require(
        sorted(metadata.get_all("License-File", [])) == list(LEGAL),
        "Wrong license files",
    )
    require(metadata.get_all("Provides-Extra") == ["dev"], "Wrong extras")
    expected = Counter(map(Requirement, RUNTIME))
    expected.update(Requirement(f'{item}; extra == "dev"') for item in DEV)
    actual = Counter(map(Requirement, metadata.get_all("Requires-Dist", [])))
    require(
        actual == expected,
        f"Wrong dependencies. Missing {expected - actual}, extra {actual - expected}",
    )


def verify_imports(source: bytes, filename: str) -> None:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source, filename)):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    unknown = names - sys.stdlib_module_names - IMPORTS - {PACKAGE}
    require(
        not unknown, f"Undeclared or project-private imports in {filename}: {unknown}"
    )


def verify_members(names: set[str], *, source: bool) -> None:
    required = SDIST if source else MODULES
    require(not required - names, f"Missing members: {sorted(required - names)}")
    package = ("src/" if source else "") + PACKAGE + "/"
    for name in names:
        path = PurePosixPath(name)
        require(
            not path.is_absolute() and ".." not in path.parts and "\\" not in name,
            f"Invalid member {name}",
        )
        require(
            name not in {package + "launch.py", package + "launch/__init__.py"},
            f"Retired launcher {name}",
        )
        if name.startswith(package):
            require(
                not path.name.startswith("test") and "tests" not in path.parts,
                f"Test in package {name}",
            )
            require(
                name.endswith(".py") or (not source and name.startswith(STATIC)),
                f"Unexpected package file {name}",
            )
        elif source:
            require(
                name in SDIST
                or name == "setup.cfg"
                or name.startswith(
                    ("tests/", "benchmarks/", "src/emperor_workbench.egg-info/")
                ),
                f"Unexpected source file {name}",
            )
        else:
            require(
                path.parts[0].startswith(PACKAGE + "-")
                and path.parts[0].endswith(".dist-info"),
                f"Unexpected wheel member {name}",
            )


def verify_sdist(path: Path) -> None:
    with tarfile.open(path, "r:gz") as archive:
        members = {}
        for member in archive:
            if member.isdir():
                continue
            root, _, name = member.name.partition("/")
            require(
                member.isfile()
                and root == path.name.removesuffix(".tar.gz")
                and name not in members,
                f"Invalid source member {member.name}",
            )
            members[name] = member
        verify_members(set(members), source=True)

        def read(name: str) -> bytes:
            stream = archive.extractfile(members[name])
            if stream is None:
                raise VerificationError(f"Missing content {name}")
            return stream.read()

        verify_metadata(read("PKG-INFO"))
        require(
            read("README.md") == (ROOT / "README.md").read_bytes(),
            "Source distribution must include the root README",
        )
        config = tomllib.loads(read("pyproject.toml").decode())
        require(
            "setuptools>=84.1.0" in config["build-system"]["requires"],
            "Unexpected setuptools build requirement",
        )
        for name in LEGAL:
            require(read(name) == (API / name).read_bytes(), f"Wrong source {name}")
        require(
            read("LICENSE") == (ROOT / "LICENSE").read_bytes(),
            "Workbench license mismatch",
        )


def verify_wheel(path: Path, *, ui: bool) -> None:
    with zipfile.ZipFile(path) as archive:
        files = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
        names = set(files)
        require(len(files) == len(names), "Duplicate wheel members")
        verify_members(names, source=False)
        info = {name.split("/")[0] for name in names if ".dist-info/" in name}
        require(len(info) == 1, "Expected one metadata directory")
        prefix = info.pop() + "/"
        verify_metadata(archive.read(prefix + "METADATA"))
        entries = configparser.ConfigParser(interpolation=None)
        entries.optionxform = str
        entries.read_string(archive.read(prefix + "entry_points.txt").decode())
        require(
            entries.sections() == ["console_scripts"]
            and dict(entries["console_scripts"]) == SCRIPTS,
            "Wrong console scripts",
        )
        for name in LEGAL:
            require(
                archive.read(prefix + "licenses/" + name) == (API / name).read_bytes(),
                f"Wrong wheel {name}",
            )
        for name in names:
            if name.endswith(".py"):
                verify_imports(archive.read(name), name)
        assets = {
            name.removeprefix(STATIC) for name in names if name.startswith(STATIC)
        }
        if not ui:
            require(not assets, "Unexpected frontend in API wheel")
            return
        licenses = [
            font.with_suffix(".OFL.txt")
            for font in (ROOT / "web/app/fonts").glob("*.woff2")
        ]
        require(bool(licenses), "Missing Workbench fonts")
        for license_file in licenses:
            require(
                license_file.name in assets
                and archive.read(STATIC + license_file.name)
                == license_file.read_bytes(),
                "Font license mismatch",
            )
        required = {"index.html", "icon.svg", *(file.name for file in licenses)}
        require(required <= assets, f"Missing frontend files {required - assets}")
        require(
            all(name.startswith("_next/static/") for name in assets - required),
            "Unexpected frontend files",
        )
        for suffix in (".js", ".css", ".woff2"):
            require(
                any(name.endswith(suffix) for name in assets),
                f"Missing {suffix} assets",
            )


def build_api(directory: Path) -> tuple[Path, Path]:
    source = directory / "api"
    source.mkdir()
    for name in (*LEGAL, "MANIFEST.in", "pyproject.toml"):
        shutil.copy2(API / name, source / name)
    shutil.copy2(ROOT / "README.md", source / "README.md")
    for tree in ("src", "tests", "benchmarks"):
        shutil.copytree(
            API / tree,
            source / tree,
            ignore=shutil.ignore_patterns(
                "__pycache__",
                "*.pyc",
                "*.egg-info",
                "_static",
                ".pytest_cache",
                ".ruff_cache",
            ),
        )
    # The default build also verifies that the wheel builds from the sdist.
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "build",
            "--quiet",
            "--dependency-constraints-txt",
            str(ROOT / "constraints/build.txt"),
            "--outdir",
            str(directory),
            str(source),
        ],
        cwd=directory,
        check=True,
    )
    (wheel,) = directory.glob("*.whl")
    (sdist,) = directory.glob("*.tar.gz")
    return wheel, sdist


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--wheel", type=Path, help="Also check an existing full UI wheel"
    )
    group.add_argument(
        "--with-ui", action="store_true", help="Also build and check the full UI wheel"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="workbench-distribution-") as tmp:
        wheel, sdist = build_api(Path(tmp))
        verify_sdist(sdist)
        verify_wheel(wheel, ui=False)
        print("Verified Workbench API sdist and wheel.")
        if args.with_ui:
            # The project launcher can run this script in Python isolated mode.
            sys.path.insert(0, str(ROOT / "tools"))
            try:
                from install import build_wheel
            finally:
                sys.path.pop(0)

            staging = Path(tmp) / "app"
            staging.mkdir()
            args.wheel = build_wheel(staging, ROOT / "constraints/build.txt")
        if args.wheel:
            verify_wheel(args.wheel, ui=True)
            print("Verified packaged Workbench UI wheel.")


if __name__ == "__main__":
    main()
