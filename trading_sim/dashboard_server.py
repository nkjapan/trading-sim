"""HAA dashboard server — simulation-only, read-only HTTP server.

SAFETY NOTICE: This server is strictly read-only with respect to trading. It
serves a static HTML dashboard and a ``/data.json`` endpoint computed from the
local virtual-portfolio JSON (``haa_papertrade``) and backtest output CSVs
(``haa_backtest``). It NEVER connects to a broker, never places orders, never
mutates portfolio state. It exposes no write endpoints.

Auth: optional HTTP Basic auth. If both ``DASH_USER`` and ``DASH_PASS``
environment variables are set, every request must present matching credentials
(401 otherwise). If they are NOT set, the server runs WITHOUT auth and logs a
warning — convenient for local testing, but you should set credentials for any
network-exposed deployment. Credentials are read from the environment only;
they are never hard-coded or read from the repo.

Usage:
    python -m trading_sim.dashboard_server --port 8080 \
        --config configs/haa_balanced_growth_lev.yaml
"""

from __future__ import annotations

import argparse
import base64
import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from trading_sim.dashboard_data import build_dashboard_data

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_HTML = PROJECT_ROOT / "dashboard" / "index.html"


def _make_handler(config_path: Path, dash_user: Optional[str], dash_pass: Optional[str]):
    auth_enabled = bool(dash_user) and bool(dash_pass)
    expected_header = None
    if auth_enabled:
        token = base64.b64encode(f"{dash_user}:{dash_pass}".encode("utf-8")).decode("ascii")
        expected_header = "Basic " + token

    class Handler(BaseHTTPRequestHandler):
        server_version = "HAADashboard/1.0"

        def log_message(self, fmt, *args):  # noqa: A003
            sys.stderr.write("[dashboard] %s - %s\n" % (self.address_string(), fmt % args))

        # --- auth ---------------------------------------------------------
        def _authorized(self) -> bool:
            if not auth_enabled:
                return True
            provided = self.headers.get("Authorization", "")
            # Constant-time compare to avoid trivial timing leaks.
            return hmac.compare_digest(provided, expected_header or "")

        def _send_401(self) -> None:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="HAA Dashboard"')
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write("401 Unauthorized\n".encode("utf-8"))

        # --- routing ------------------------------------------------------
        def do_HEAD(self) -> None:  # noqa: N802
            if not self._authorized():
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="HAA Dashboard"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                ctype = "text/html; charset=utf-8"
                code = 200
            elif path == "/data.json":
                ctype = "application/json; charset=utf-8"
                code = 200
            elif path == "/healthz":
                ctype = "text/plain; charset=utf-8"
                code = 200
            else:
                ctype = "text/plain; charset=utf-8"
                code = 404
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                self._send_401()
                return

            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._serve_html()
            elif path == "/data.json":
                self._serve_data()
            elif path == "/healthz":
                self._serve_text("ok")
            else:
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write("404 Not Found\n".encode("utf-8"))

        def _serve_html(self) -> None:
            try:
                body = DASHBOARD_HTML.read_bytes()
            except OSError:
                self.send_response(500)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write("dashboard/index.html not found\n".encode("utf-8"))
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _serve_data(self) -> None:
            # Recompute on every request so live state is always fresh.
            # Read-only: build_dashboard_data never mutates anything.
            try:
                data = build_dashboard_data(config_path)
                payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
                status = 200
            except Exception as exc:  # never 500-crash the endpoint
                payload = json.dumps(
                    {"error": f"failed to build dashboard data: {exc}"},
                    ensure_ascii=False,
                ).encode("utf-8")
                status = 200
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _serve_text(self, text: str) -> None:
            body = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Serve the HAA paper-trading dashboard (read-only, simulation-only)."
    )
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", type=str, default="0.0.0.0")
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "haa_balanced_growth_lev.yaml",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    dash_user = os.environ.get("DASH_USER")
    dash_pass = os.environ.get("DASH_PASS")

    if dash_user and dash_pass:
        print(f"[dashboard] HTTP Basic auth ENABLED (user={dash_user!r}).")
    else:
        print(
            "[dashboard] WARNING: HTTP Basic auth DISABLED. "
            "Set DASH_USER and DASH_PASS env vars to require credentials."
        )

    handler = _make_handler(args.config, dash_user, dash_pass)
    httpd = ThreadingHTTPServer((args.host, args.port), handler)
    print(
        f"[dashboard] serving on http://{args.host}:{args.port}  "
        f"(config={args.config}) — simulation-only, read-only."
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[dashboard] shutting down.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
