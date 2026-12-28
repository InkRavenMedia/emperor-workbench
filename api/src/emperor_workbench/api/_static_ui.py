"""Public routes for the installed single-origin Workbench."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from starlette.staticfiles import StaticFiles

_PUBLIC_ROOT = Path(__file__).resolve().parents[1] / "_static"
_ASSET_SUFFIXES = {".css", ".js", ".svg", ".woff2", ".webp", ".png", ".jpg"}


def mount_installed_ui(api: FastAPI) -> None:
    # Never use the project, working directory or package root as a document root.
    chunks = _PUBLIC_ROOT / "_next" / "static"
    if (
        chunks.resolve() != chunks
        or not chunks.is_dir()
        or not (_PUBLIC_ROOT / "index.html").is_file()
    ):
        raise RuntimeError("Workbench UI is missing. Run mise run workbench:install.")
    public = StaticFiles(directory=_PUBLIC_ROOT)
    assets = StaticFiles(directory=chunks)

    async def index(request: Request) -> Response:
        response = await public.get_response("index.html", request.scope)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "connect-src 'self'; base-uri 'none'; "
            "frame-ancestors 'none'; object-src 'none'"
        )
        return response

    async def icon(request: Request) -> Response:
        return await public.get_response("icon.svg", request.scope)

    async def asset(request: Request) -> Response:
        path = request.path_params["asset"]
        if (
            "\\" in path
            or ":" in path
            or any(not part or part.startswith(".") for part in path.split("/"))
            or Path(path).suffix not in _ASSET_SUFFIXES
        ):
            raise HTTPException(status_code=404)
        return await assets.get_response(path, request.scope)

    # Starlette routes stay out of the public API/operation catalog.
    api.add_route("/", index, methods=["GET"])
    api.add_route("/index.html", index, methods=["GET"])
    api.add_route("/icon.svg", icon, methods=["GET"])
    api.add_route("/_next/static/{asset:path}", asset, methods=["GET"])
