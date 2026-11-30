#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".ico": "image/x-icon",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
}


def resolve_preview_file(root: Path, raw_url: str) -> Path:
    pathname = unquote(urlsplit(raw_url).path or "/")
    relative = "index.html" if pathname == "/" else pathname.lstrip("/")
    candidate = (root / relative).resolve()
    if candidate != root and not candidate.is_relative_to(root):
        raise PermissionError("Refusing path outside preview root.")
    if not candidate.is_file():
        raise FileNotFoundError(relative)
    return candidate


def create_preview_server(root: str | Path, host: str = "0.0.0.0", port: int = 4173) -> ThreadingHTTPServer:
    resolved_root = Path(root).resolve()

    class PreviewHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self._serve(send_body=True)

        def do_HEAD(self) -> None:  # noqa: N802
            self._serve(send_body=False)

        def _serve(self, *, send_body: bool) -> None:
            try:
                target = resolve_preview_file(resolved_root, self.path)
                payload = target.read_bytes()
            except (FileNotFoundError, PermissionError, OSError):
                body = b"Not found"
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                if send_body:
                    self.wfile.write(body)
                return

            content_type = CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if send_body:
                self.wfile.write(payload)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    return ThreadingHTTPServer((host, port), PreviewHandler)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(args[0] if args else ".").resolve()
    host = os.environ.get("PREVIEW_HOST", "0.0.0.0")
    port = int(os.environ.get("PREVIEW_PORT", "4173"))
    server = create_preview_server(root, host=host, port=port)
    print(f"Preview listening on {port} serving {root}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
