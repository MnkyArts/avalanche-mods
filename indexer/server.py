"""Serves the published files and nothing else: a fixed set of names, read from the public folder."""
from __future__ import annotations

import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROUTE = re.compile(r"^(?:/registry)?/v1/(index\.json|index\.json\.sig|status\.json|(?:site|refused)-[0-9a-f]{12}\.json|media/[0-9a-f]{64}\.webp)$")
TYPES = {".json": "application/json; charset=utf-8", ".sig": "text/plain; charset=utf-8", ".webp": "image/webp"}
MUTABLE = {"index.json", "index.json.sig", "status.json"}


def serve(public: Path, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = 20
        server_version = "avalanche-mods"
        sys_version = ""

        def _send(self, head_only: bool) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/health", "/registry/health"):
                return self._reply(200, b"ok\n", "text/plain; charset=utf-8", "no-store", head_only)
            m = ROUTE.match(path)
            f = public / "v1" / m.group(1) if m else None
            if not f or not f.is_file():
                return self._reply(404, b"not found\n", "text/plain; charset=utf-8", "no-store", head_only)
            data = f.read_bytes()
            name = m.group(1)
            cache = "no-cache" if name in MUTABLE else "public, max-age=31536000, immutable"
            self._reply(200, data, TYPES[Path(name).suffix], cache, head_only)

        def _reply(self, code: int, data: bytes, ctype: str, cache: str, head_only: bool) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Robots-Tag", "noindex")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            if not head_only:
                self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            self._send(False)

        def do_HEAD(self) -> None:  # noqa: N802
            self._send(True)

        def log_message(self, fmt: str, *args) -> None:
            if "/health" not in self.path:
                super().log_message(fmt, *args)

    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, name="http", daemon=True).start()
    return httpd
