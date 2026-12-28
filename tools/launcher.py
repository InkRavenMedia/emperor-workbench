"""Control a single local Workbench installation from its Emperor project."""

from __future__ import annotations

import argparse
import errno
import json
import math
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path.cwd()
APP_ROOT = REPOSITORY_ROOT / "apps" / "workbench"
COMMAND = r".\apps\workbench\run.cmd" if os.name == "nt" else "./apps/workbench/run"
PYTHON = Path("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _project_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    if raw is not None and not raw.strip():
        raise SystemExit(f"{name} must not be empty.")
    path = Path(raw).expanduser() if raw else default
    return Path(os.path.abspath(REPOSITORY_ROOT / path))


# Service control files stay at a fixed location even when an operator changes
# the data overrides between start, status, stop or upgrade.
RUNTIME_ROOT = APP_ROOT / "runtime"
DATA_ROOT = _project_path("WORKBENCH_RUNTIME_ROOT", RUNTIME_ROOT)


def _registration() -> dict[str, Any]:
    for path in (APP_ROOT.parent, APP_ROOT, APP_ROOT / "install.json"):
        _reject_runtime_link(path)
    registration = _read_json(APP_ROOT / "install.json")
    if not registration or registration.get("project") != str(REPOSITORY_ROOT):
        raise SystemExit(
            "Missing or foreign Workbench installation. Run mise run workbench:install."
        )
    release = registration.get("release")
    if not isinstance(release, str) or not re.fullmatch(r"[a-f0-9]{32}", release):
        raise SystemExit("Invalid Workbench release identifier.")
    directory = APP_ROOT / "releases" / release
    if directory.resolve() != directory:
        raise SystemExit("Refusing a linked Workbench release.")
    dev = registration.get("developmentSource")
    if dev is not None and dev != str(directory):
        raise SystemExit("Invalid Workbench development directory.")
    return registration


def _require_venv_python() -> Path:
    venv = APP_ROOT / "releases" / _registration()["release"] / "venv"
    if venv.resolve() != venv or not (venv / PYTHON).is_file():
        raise SystemExit(
            "Workbench environment unavailable. Run mise run workbench:install."
        )
    return venv / PYTHON


def check_host() -> Path:
    """Obtain the exact site directory of the host's editable installation."""
    host = REPOSITORY_ROOT / "torchenv"
    if host.resolve() != host or not (host / PYTHON).is_file():
        raise SystemExit("Run mise run setup in the target Emperor project first.")
    probe = """
from importlib.util import find_spec
from pathlib import Path
import sys, sysconfig
project = Path.cwd()
if Path(sys.prefix).resolve() != project / "torchenv":
    raise SystemExit("Wrong Emperor interpreter.")
for name in ("emperor", "model_runtime", "models"):
    spec = find_spec(name)
    expected = project / "src" / name / "__init__.py"
    if not spec or not spec.origin or Path(spec.origin).resolve() != expected:
        raise SystemExit(f"Wrong or missing {name} for {project}. Run mise run setup.")
print(sysconfig.get_path("purelib"))
"""
    result = subprocess.run(
        [str(host / PYTHON), "-I", "-B", "-c", probe],
        cwd=REPOSITORY_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        check=True,
    )
    site = Path(result.stdout.strip())
    if not site.is_dir() or not site.resolve().is_relative_to(host):
        raise SystemExit("Invalid Emperor environment path.")
    return site


def _verify_workbench(development_source: Path | None) -> None:
    site = check_host()
    import importlib.util
    import sysconfig

    if str(site) not in sys.path:
        raise SystemExit("Emperor environment changed. Reinstall Workbench.")
    package = Path(sysconfig.get_path("purelib")) / "emperor_workbench"
    if development_source:
        package = development_source / "api/src/emperor_workbench"
    for name in ("emperor", "model_runtime", "models", "emperor_workbench"):
        path = (
            package if name == "emperor_workbench" else REPOSITORY_ROOT / "src" / name
        )
        spec = importlib.util.find_spec(name)
        if (
            not spec
            or not spec.origin
            or Path(spec.origin).resolve() != path / "__init__.py"
        ):
            raise SystemExit(
                f"Wrong or missing {name} for {REPOSITORY_ROOT}. Reinstall Workbench."
            )
    if not development_source and not (package / "_static/index.html").is_file():
        raise SystemExit("Workbench browser assets are missing. Reinstall Workbench.")


def cache_environment() -> dict[str, str]:
    cache = APP_ROOT / "cache"
    _reject_runtime_link(cache)
    temporary = cache / "tmp"
    _reject_runtime_link(temporary)
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONPATH", "PYTHONHOME", "EMPEROR_PROJECT_ADAPTER_COMMAND"}
    }
    env.update(
        {
            "TMPDIR": str(temporary),
            "TMP": str(temporary),
            "TEMP": str(temporary),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "NEXT_TELEMETRY_DISABLED": "1",
            "WORKBENCH_PROJECT_ROOT": str(REPOSITORY_ROOT),
            "WORKBENCH_RUNTIME_ROOT": str(DATA_ROOT),
        }
    )
    for name, folder in {
        "XDG_CACHE_HOME": "xdg",
        "MPLCONFIGDIR": "matplotlib",
        "HF_HOME": "huggingface",
        "TORCH_HOME": "torch",
        "TRITON_CACHE_DIR": "triton",
        "NUMBA_CACHE_DIR": "numba",
        "TORCHINDUCTOR_CACHE_DIR": "inductor",
        "CUDA_CACHE_PATH": "cuda",
        "PIP_CACHE_DIR": "pip",
        "npm_config_logs_dir": "npm-logs",
    }.items():
        _reject_runtime_link(cache / folder)
        env[name] = str(cache / folder)
    if env.get("npm_config_offline") != "true" or not env.get("npm_config_cache"):
        _reject_runtime_link(cache / "npm")
        env["npm_config_cache"] = str(cache / "npm")
    return env


@dataclass(frozen=True, slots=True)
class ServiceSpec:
    name: str
    port: int
    command: tuple[str, ...]
    command_identity: str
    cwd: Path
    environment: dict[str, str]
    ready_url: str

    @property
    def project_paths(self) -> dict[str, str]:
        names = (
            "WORKBENCH_PROJECT_ROOT",
            "WORKBENCH_API_LOGS_ROOT",
            "WORKBENCH_API_SNAPSHOTS_ROOT",
            "WORKBENCH_API_STATE_ROOT",
            "WORKBENCH_STATIC_EXPORT",
            "NEXT_PUBLIC_WORKBENCH_API_URL",
        )
        return {key: self.environment[key] for key in names if key in self.environment}

    @property
    def metadata_path(self) -> Path:
        return RUNTIME_ROOT / f"{self.name}.json"

    @property
    def log_path(self) -> Path:
        return RUNTIME_ROOT / f"{self.name}.log"


_RUNTIME_METADATA_REQUIRED_KEYS = frozenset(
    {
        "argv",
        "commandIdentity",
        "createTime",
        "pid",
        "port",
    }
)
_RUNTIME_METADATA_OPTIONAL_KEYS = frozenset({"jobName", "projectPaths"})


@dataclass(frozen=True, slots=True)
class _RuntimeProcessMetadata:
    argv: tuple[str, ...]
    command_identity: str
    create_time: float
    pid: int
    port: int
    job_name: str | None


@dataclass(frozen=True, slots=True)
class _RuntimeProcessObservation:
    process: Any
    metadata: _RuntimeProcessMetadata


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, encoding="utf-8", delete=False
    ) as stream:
        json.dump(payload, stream, indent=2, sort_keys=True)
        stream.write("\n")
    os.replace(stream.name, path)


def _protect_runtime_path(path: Path) -> None:
    _reject_runtime_link(path)
    if os.name == "posix":
        path.chmod(0o700 if path.is_dir() else 0o600)
        return
    if os.name == "nt":
        # A first installation can add pywin32 and its .pth file after this
        # interpreter started. Apply the ACL in the freshly installed environment.
        helper = Path(__file__).with_name("_emperor_windows_jobs.py")
        subprocess.run(
            [str(_require_venv_python()), "-I", "-B", str(helper), str(path)],
            check=True,
        )


def _reject_runtime_link(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (
        stat.S_ISLNK(info.st_mode)
        or (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1)
    ):
        raise SystemExit(f"Refusing link-like Workbench path: {path}")


def _set_launcher_lock(fd: int, *, release: bool) -> None:
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_UNLCK if release else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        mode = fcntl.LOCK_UN if release else fcntl.LOCK_EX | fcntl.LOCK_NB
        fcntl.flock(fd, mode)


@contextmanager
def launcher_lock(*, timeout: float = 30.0) -> Iterator[None]:
    """Serialize installation and service control on one stable lock file."""
    path = APP_ROOT / "launcher.lock"
    for component in (APP_ROOT.parent, APP_ROOT, path):
        _reject_runtime_link(component)
    if path.exists() and not path.is_file():
        raise SystemExit(f"Expected a regular Workbench lock file: {path}")
    # Never truncate or unlink a lock file that another process may have open.
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                _set_launcher_lock(fd, release=False)
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Timed out waiting for Workbench.") from error
                time.sleep(min(remaining, 0.05))
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or not os.path.samestat(info, path.lstat())
            ):
                raise SystemExit(f"Invalid or replaced Workbench lock file: {path}")
            yield
        finally:
            _set_launcher_lock(fd, release=True)
    finally:
        os.close(fd)


def resolve_executable(name: str, *, windows_name: str | None = None) -> str:
    candidates = [windows_name, name] if os.name == "nt" else [name]
    for candidate in candidates:
        if candidate and (resolved := shutil.which(candidate)):
            return resolved
    expected = windows_name if os.name == "nt" and windows_name else name
    raise SystemExit(f"Required executable not found on PATH: {expected}")


def _port(value: str | None, default: int, name: str) -> int:
    try:
        result = int(value) if value is not None else default
    except ValueError as exc:
        raise SystemExit(f"{name} must be an integer port.") from exc
    if not 1 <= result <= 65535:
        raise SystemExit(f"{name} must be between 1 and 65535.")
    return result


def _private_directory(path: Path) -> None:
    if REPOSITORY_ROOT.is_relative_to(path) or Path.home().is_relative_to(path):
        raise SystemExit(f"Use a dedicated private Workbench directory: {path}")
    for component in (*reversed(path.parents), path):
        _reject_runtime_link(component)
    # Python 3.13 creates a private directory on Windows with mode 0700,
    # even on first install before the optional pywin32 package is available.
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    _protect_runtime_path(path)


def service_specs(development_source: Path | None = None) -> tuple[ServiceSpec, ...]:
    python = _require_venv_python()
    frontend_port = _port(
        os.environ.get("WORKBENCH_FRONTEND_PORT"), 9000, "WORKBENCH_FRONTEND_PORT"
    )
    backend_port = _port(
        os.environ.get("WORKBENCH_BACKEND_PORT"),
        9999 if development_source else frontend_port,
        "WORKBENCH_BACKEND_PORT",
    )
    environment = cache_environment()
    environment.update(
        {
            "WORKBENCH_PROJECT_ROOT": str(REPOSITORY_ROOT),
            "VIRTUAL_ENV": str(python.parents[1]),
            "WORKBENCH_STATIC_EXPORT": "0" if development_source else "1",
            "WORKBENCH_RUNTIME_ROOT": str(DATA_ROOT),
            "WORKBENCH_API_LOGS_ROOT": str(
                _project_path("WORKBENCH_API_LOGS_ROOT", REPOSITORY_ROOT / "logs")
            ),
            "WORKBENCH_API_SNAPSHOTS_ROOT": str(
                _project_path("WORKBENCH_API_SNAPSHOTS_ROOT", DATA_ROOT / "snapshots")
            ),
            "WORKBENCH_API_STATE_ROOT": str(
                _project_path("WORKBENCH_API_STATE_ROOT", DATA_ROOT / "state")
            ),
        }
    )
    environment.setdefault("WORKBENCH_API_ALLOW_LOG_IMPORTS", "true")
    environment.setdefault("WORKBENCH_API_ALLOW_UNSAFE_LOCAL_MUTATIONS", "true")
    backend_command = [
        str(python),
        "-I",
        "-B",
        "-m",
        "emperor_workbench",
        "--host",
        "127.0.0.1",
        "--port",
        str(backend_port),
    ]
    if development_source and os.environ.get(
        "WORKBENCH_BACKEND_RELOAD", "true"
    ).lower() not in {"0", "false", "no"}:
        backend_command.append("--reload")
    backend = ServiceSpec(
        "backend",
        backend_port,
        tuple(backend_command),
        "emperor_workbench",
        REPOSITORY_ROOT,
        environment,
        f"http://127.0.0.1:{backend_port}/health",
    )
    if not development_source:
        return (backend,)
    environment.setdefault(
        "WORKBENCH_API_CORS_ORIGINS",
        json.dumps(
            [f"http://{host}:{frontend_port}" for host in ("127.0.0.1", "localhost")]
        ),
    )
    web = development_source / "web"
    node = resolve_executable("node", windows_name="node.exe")
    frontend_environment = {
        key: value
        for key, value in environment.items()
        if not key.startswith("WORKBENCH_API_")
    }
    frontend_environment.update(
        {
            "NEXT_PUBLIC_WORKBENCH_API_URL": f"http://127.0.0.1:{backend_port}",
            "NEXT_PUBLIC_WORKBENCH_PROJECT_BOUND": "1",
            "PORT": str(frontend_port),
        }
    )
    frontend = ServiceSpec(
        "frontend",
        frontend_port,
        (
            node,
            str(web / "scripts" / "start-next.mjs"),
            "dev",
            "--hostname",
            "127.0.0.1",
        ),
        "scripts/start-next.mjs",
        web,
        frontend_environment,
        f"http://127.0.0.1:{frontend_port}/",
    )
    return backend, frontend


def _http_ready(url: str, *, timeout: float = 0.6) -> bool:
    try:
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with client.open(url, timeout=timeout) as response:
            return response.url == url and 200 <= response.status < 400
    except (OSError, urllib.error.URLError):
        return False


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _same_executable(observed: str, expected: str) -> bool:
    try:
        return os.path.samefile(observed, expected)
    except OSError:
        return os.path.normcase(os.path.abspath(observed)) == os.path.normcase(
            os.path.abspath(expected)
        )


def _same_argv(
    observed: list[str] | tuple[str, ...], expected: tuple[str, ...]
) -> bool:
    return (
        bool(observed)
        and bool(expected)
        and _same_executable(observed[0], expected[0])
        and tuple(observed[1:]) == expected[1:]
    )


def _launcher_options_match(arguments: tuple[str, ...], *, port: int) -> bool:
    observed_port: str | None = None
    observed_host = False
    observed_reload = False
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == "--reload":
            if observed_reload:
                return False
            observed_reload = True
            index += 1
            continue
        if argument == "--host":
            if observed_host or index + 1 >= len(arguments):
                return False
            observed_host = bool(arguments[index + 1])
            if not observed_host:
                return False
            index += 2
            continue
        if argument.startswith("--host="):
            if observed_host or not argument.removeprefix("--host="):
                return False
            observed_host = True
            index += 1
            continue
        if argument == "--port":
            if observed_port is not None or index + 1 >= len(arguments):
                return False
            observed_port = arguments[index + 1]
            index += 2
            continue
        if argument.startswith("--port="):
            if observed_port is not None:
                return False
            observed_port = argument.removeprefix("--port=")
            index += 1
            continue
        return False
    return observed_port == str(port)


def _backend_module_command_matches(
    spec: ServiceSpec,
    argv: tuple[str, ...],
    *,
    module: str,
) -> bool:
    return (
        len(argv) >= 5
        and Path(argv[0]) == Path(spec.command[0])
        and argv[1:5] == ("-I", "-B", "-m", module)
        and _launcher_options_match(argv[5:], port=spec.port)
    )


def _metadata_matches_current_command(
    spec: ServiceSpec,
    *,
    command_identity: str,
    argv: tuple[str, ...],
) -> bool:
    if spec.name == "backend":
        return (
            command_identity == spec.command_identity
            and _backend_module_command_matches(
                spec,
                argv,
                module=spec.command_identity,
            )
        )
    if command_identity != spec.command_identity or not argv:
        return False
    if spec.name == "frontend":
        if len(argv) != 5 or argv[2:] != ("dev", "--hostname", "127.0.0.1"):
            return False
        if not _same_executable(argv[0], spec.command[0]):
            return False
        if not _same_executable(argv[1], spec.command[1]):
            return False
        return True
    if not _same_executable(argv[0], spec.command[0]):
        return False
    if command_identity.casefold() not in " ".join(argv[1:]).casefold():
        return False
    return True


def _runtime_metadata(
    spec: ServiceSpec,
    payload: dict[str, Any] | None,
) -> _RuntimeProcessMetadata | None:
    if payload is None:
        return None
    keys = frozenset(payload)
    if not _RUNTIME_METADATA_REQUIRED_KEYS.issubset(keys) or not keys.issubset(
        _RUNTIME_METADATA_REQUIRED_KEYS | _RUNTIME_METADATA_OPTIONAL_KEYS
    ):
        return None
    raw_argv = payload.get("argv")
    command_identity = payload.get("commandIdentity")
    raw_create_time = payload.get("createTime")
    raw_pid = payload.get("pid")
    raw_port = payload.get("port")
    raw_job_name = payload.get("jobName")
    if (
        not isinstance(raw_argv, list)
        or not raw_argv
        or any(not isinstance(argument, str) or not argument for argument in raw_argv)
        or not isinstance(command_identity, str)
        or not command_identity
        or isinstance(raw_create_time, bool)
        or not isinstance(raw_create_time, (int, float))
        or not math.isfinite(float(raw_create_time))
        or float(raw_create_time) <= 0
        or isinstance(raw_pid, bool)
        or not isinstance(raw_pid, int)
        or raw_pid <= 0
        or isinstance(raw_port, bool)
        or not isinstance(raw_port, int)
        or raw_port != spec.port
        or (
            raw_job_name is not None
            and (not isinstance(raw_job_name, str) or not raw_job_name)
        )
    ):
        return None
    argv = tuple(raw_argv)
    if not _metadata_matches_current_command(
        spec,
        command_identity=command_identity,
        argv=argv,
    ):
        return None
    return _RuntimeProcessMetadata(
        argv=argv,
        command_identity=command_identity,
        create_time=float(raw_create_time),
        pid=raw_pid,
        port=raw_port,
        job_name=raw_job_name,
    )


def _validated_runtime_process(
    spec: ServiceSpec,
    *,
    require_current_command: bool,
) -> _RuntimeProcessObservation | None:
    import psutil

    _reject_runtime_link(spec.metadata_path)
    metadata = _runtime_metadata(spec, _read_json(spec.metadata_path))
    if metadata is None:
        return None
    if require_current_command and not _same_argv(metadata.argv, spec.command):
        return None
    try:
        process = psutil.Process(metadata.pid)
        if abs(process.create_time() - metadata.create_time) > 0.01:
            return None
        if process.status() == psutil.STATUS_ZOMBIE:
            return None
        if Path(process.cwd()).resolve() != spec.cwd.resolve():
            return None
        observed_argv = process.cmdline()
        if not isinstance(observed_argv, list) or not _same_argv(
            observed_argv,
            metadata.argv,
        ):
            return None
        return _RuntimeProcessObservation(process=process, metadata=metadata)
    except (OSError, psutil.Error, ValueError):
        return None


def _terminate_process_tree(process) -> None:
    import psutil

    descendants = process.children(recursive=True)
    targets = [*reversed(descendants), process]
    for target in targets:
        try:
            target.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(targets, timeout=5.0)
    for target in alive:
        try:
            target.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=5.0)


def _terminate_runtime_process(
    spec: ServiceSpec,
    observation: _RuntimeProcessObservation,
) -> None:
    import psutil

    process = observation.process
    descendants = process.children(recursive=True)
    targets = [*reversed(descendants), process]
    if os.name == "nt":
        try:
            process.send_signal(signal.CTRL_BREAK_EVENT)
        except (AttributeError, psutil.Error, OSError):
            pass
        _, alive = psutil.wait_procs(targets, timeout=5.0)
        if process in alive:
            _terminate_windows_service_job(
                observation.metadata.job_name, spec, process.pid
            )
            _, alive = psutil.wait_procs(alive, timeout=5.0)
        for target in alive:
            try:
                target.kill()
            except psutil.Error:
                pass
        psutil.wait_procs(alive, timeout=5.0)
        return
    _terminate_process_tree(process)


def _drain_runtime_metadata(spec: ServiceSpec) -> bool:
    observation = _validated_runtime_process(
        spec,
        require_current_command=False,
    )
    if observation is None:
        spec.metadata_path.unlink(missing_ok=True)
        return False
    print(
        f"Replacing previous Workbench {spec.name} process "
        f"(PID {observation.process.pid}, port {spec.port})..."
    )
    _terminate_runtime_process(spec, observation)
    spec.metadata_path.unlink(missing_ok=True)
    _wait_for_stopped_port(spec)
    return True


def _wait_ready(spec: ServiceSpec, process, timeout: float | None = None) -> None:
    # Next compiles the first page on demand. Allow a cold build to finish
    # without repeatedly cancelling the initial HTTP request.
    frontend = spec.name == "frontend"
    if timeout is None:
        timeout = 120.0 if frontend else 45.0
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not process.is_running() or process.status() == "zombie":
            raise SystemExit(
                f"Workbench {spec.name} exited during startup. See {spec.log_path}"
            )
        if _http_ready(spec.ready_url, timeout=5.0 if frontend else 0.6):
            return
        time.sleep(0.1)
    raise SystemExit(
        f"Workbench {spec.name} did not become HTTP-ready at {spec.ready_url}. "
        f"See {spec.log_path}"
    )


def _windows_service_job_name(spec: ServiceSpec) -> str:
    from _emperor_windows_jobs import service_job_object_name

    release = APP_ROOT / "releases" / _registration()["release"]
    return service_job_object_name(spec.name, spec.port, release=release)


def _start_service(spec: ServiceSpec) -> bool:
    """Ensure the service is ready and report whether this call started it."""
    import psutil

    _reject_runtime_link(spec.metadata_path)
    _reject_runtime_link(spec.log_path)
    existing = _validated_runtime_process(
        spec,
        require_current_command=True,
    )
    if existing is not None:
        if _http_ready(spec.ready_url):
            print(
                "Workbench "
                f"{spec.name}: running (PID {existing.process.pid}, port {spec.port})"
            )
            return False
        _wait_ready(spec, existing.process)
        return False
    _drain_runtime_metadata(spec)
    if _port_open(spec.port):
        raise SystemExit(
            f"Port {spec.port} is already occupied by an unverified process; "
            f"refusing to start Workbench {spec.name}."
        )
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    _protect_runtime_path(RUNTIME_ROOT)
    windows_job = None
    with spec.log_path.open("ab", buffering=0) as log_file:
        kwargs: dict[str, Any] = {
            "cwd": spec.cwd,
            "env": spec.environment,
            "stdin": subprocess.DEVNULL,
            "stdout": log_file,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if os.name == "posix":
            kwargs["start_new_session"] = True
        if os.name == "nt":
            from _emperor_windows_jobs import WindowsJob, WindowsJobLimits

            windows_job = WindowsJob.create(
                name=_windows_service_job_name(spec),
                limits=WindowsJobLimits(
                    memory_bytes=64 * 1024**3,
                    cpu_count=os.cpu_count() or 1,
                    process_count=512,
                ),
            )
            process = windows_job.start_suspended(
                list(spec.command),
                cwd=spec.cwd,
                env=spec.environment,
                stdout=log_file,
                stderr=log_file,
                detached=True,
            )
        else:
            process = subprocess.Popen(list(spec.command), **kwargs)  # noqa: S603
    try:
        observed = psutil.Process(process.pid)
        _write_json_atomic(
            spec.metadata_path,
            {
                "argv": list(spec.command),
                "commandIdentity": spec.command_identity,
                "createTime": observed.create_time(),
                "jobName": windows_job.name if windows_job is not None else None,
                "pid": process.pid,
                "port": spec.port,
                "projectPaths": spec.project_paths,
            },
        )
        _protect_runtime_path(spec.metadata_path)
        _protect_runtime_path(spec.log_path)
        _wait_ready(spec, observed)
    except BaseException as error:
        # Metadata may not exist yet. Use our own new session or Job handle.
        try:
            if windows_job is not None:
                windows_job.terminate(1)
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait(timeout=5.0)
            spec.metadata_path.unlink(missing_ok=True)
        except Exception as cleanup_error:
            error.add_note(f"Service startup rollback failed: {cleanup_error}")
        raise
    print(f"Workbench {spec.name}: started (PID {process.pid}, port {spec.port})")
    return True


def _stop_service(spec: ServiceSpec, *, quiet: bool = False) -> None:
    _reject_runtime_link(spec.metadata_path)
    _reject_runtime_link(spec.log_path)
    observation = _validated_runtime_process(
        spec,
        require_current_command=False,
    )
    if observation is None:
        spec.metadata_path.unlink(missing_ok=True)
        if not quiet:
            print(f"Workbench {spec.name}: stopped")
        return
    _terminate_runtime_process(spec, observation)
    spec.metadata_path.unlink(missing_ok=True)
    _wait_for_stopped_port(spec)
    if not quiet:
        print(f"Workbench {spec.name}: stopped")


def _terminate_windows_service_job(
    name: str | None,
    spec: ServiceSpec,
    pid: int,
) -> None:
    if name is None or name != _windows_service_job_name(spec):
        return
    from _emperor_windows_jobs import WindowsJob

    job = WindowsJob.open(name)
    if job is None:
        return
    try:
        if pid in job.process_ids():
            job.terminate(1)
            try:
                job.wait_empty(5.0)
            except TimeoutError:
                pass
    finally:
        job.close()


def _wait_for_stopped_port(spec: ServiceSpec) -> None:
    deadline = time.monotonic() + 5.0
    while _port_open(spec.port) and time.monotonic() < deadline:
        time.sleep(0.1)
    if _port_open(spec.port):
        raise SystemExit(
            f"Workbench {spec.name} process tree stopped but port "
            f"{spec.port} remains open."
        )


def _recorded_spec(spec: ServiceSpec, *, starting: bool) -> ServiceSpec:
    """Retain control of a verified service if its port override was removed."""
    _reject_runtime_link(spec.metadata_path)
    payload = _read_json(spec.metadata_path) or {}
    port = payload.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        return spec
    recorded = replace(
        spec, port=port, ready_url=spec.ready_url.replace(f":{spec.port}/", f":{port}/")
    )
    if not _validated_runtime_process(recorded, require_current_command=False):
        return spec
    if starting and (
        port != spec.port or payload.get("projectPaths") != spec.project_paths
    ):
        raise SystemExit(
            "Workbench is already running with different settings. "
            f"Run {COMMAND} stop before restarting."
        )
    return recorded


def workbench(action: str) -> int:
    with launcher_lock():
        source = _registration().get("developmentSource")
        development = Path(source) if source else None
        if action == "dev":
            if not development:
                raise SystemExit(
                    "From Workbench sources, run mise run workbench:install-dev."
                )
            action = "start"
        _reject_runtime_link(RUNTIME_ROOT)
        owner = RUNTIME_ROOT / "project.json"
        _reject_runtime_link(owner)
        binding = {"project": str(REPOSITORY_ROOT)}
        if owner.exists() and _read_json(owner) != binding:
            raise SystemExit("Workbench runtime belongs to another project.")
        if action == "start":
            _private_directory(RUNTIME_ROOT)
            if not owner.exists():
                _write_json_atomic(owner, binding)
        specs = tuple(
            _recorded_spec(spec, starting=action == "start")
            for spec in service_specs(development)
        )
        if action == "start":
            _verify_workbench(development)
            started: list[ServiceSpec] = []
            try:
                for spec in specs:
                    if _start_service(spec):
                        started.append(spec)
            except BaseException:
                for spec in reversed(started):
                    _stop_service(spec, quiet=True)
                raise
            print(f"Open http://127.0.0.1:{specs[-1].port}/")
        elif action == "stop":
            for spec in reversed(specs):
                _stop_service(spec)
        elif action == "status":
            for spec in specs:
                observation = _validated_runtime_process(
                    spec,
                    require_current_command=False,
                )
                process = observation.process if observation is not None else None
                ready = process is not None and _http_ready(spec.ready_url)
                state = "running" if ready else ("unhealthy" if process else "stopped")
                suffix = f" (PID {process.pid}, port {spec.port})" if process else ""
                print(f"Workbench {spec.name}: {state}{suffix}")
        else:
            raise SystemExit(f"Unknown Workbench action: {action}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "status", "stop", "dev", "verify"))
    args = parser.parse_args()
    python = _require_venv_python()
    if Path(__file__).resolve() != APP_ROOT / "launcher.py":
        raise SystemExit("Run the installed launcher from the correct Emperor root.")
    environment = cache_environment()
    Path(environment["TMPDIR"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    if Path(sys.prefix).resolve() != python.parents[1]:
        return subprocess.run(
            [str(python), "-I", "-B", str(APP_ROOT / "launcher.py"), *sys.argv[1:]],
            cwd=REPOSITORY_ROOT,
            env=environment,
            check=False,
        ).returncode
    os.environ.clear()
    os.environ.update(environment)
    # Only the installer-owned directory supplies adjacent platform helpers.
    sys.path.insert(0, str(APP_ROOT))
    if args.action == "verify":
        from verify_installation import verify

        with tempfile.TemporaryDirectory(dir=APP_ROOT, prefix="verify-") as tmp:
            verify(REPOSITORY_ROOT, Path(tmp))
        return 0
    return workbench(args.action)


if __name__ == "__main__":
    raise SystemExit(main())
