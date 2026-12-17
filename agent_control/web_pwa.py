"""Serve the built PWA shell on the same origin as the API."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


def mount_pwa(app: FastAPI, directory: Path) -> None:
    app.mount("/assets", StaticFiles(directory=directory / "assets"), name="pwa_assets")
    app.mount("/icons", StaticFiles(directory=directory / "icons"), name="pwa_icons")

    @app.get("/")
    @app.get("/index.html")
    def index() -> FileResponse:
        return FileResponse(directory / "index.html", media_type="text/html")

    @app.get("/manifest.webmanifest")
    def manifest() -> FileResponse:
        return FileResponse(directory / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/sw.js")
    def service_worker() -> FileResponse:
        return FileResponse(directory / "sw.js", media_type="text/javascript")
