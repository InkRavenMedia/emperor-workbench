from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port must be an integer") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the Emperor Workbench API.")
    parser.add_argument(
        "--host",
        default=os.environ.get("WORKBENCH_BACKEND_HOST", "127.0.0.1"),
    )
    parser.add_argument(
        "--port",
        type=_port,
        default=os.environ.get("WORKBENCH_BACKEND_PORT", "9999"),
    )
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args(argv)

    import uvicorn

    options = {}
    if args.reload and (project := os.environ.get("WORKBENCH_PROJECT_ROOT")):
        options["reload_dirs"] = [
            str(Path(__file__).resolve().parent),
            str(Path(project) / "src"),
        ]
    uvicorn.run(
        "emperor_workbench.api:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        reset_contextvars=True,
        **options,
    )


if __name__ == "__main__":
    main()


__all__ = ["main"]
