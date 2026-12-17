"""The HTTP server, using only Python's standard library.

Start it from the project folder:
    python -m llmgateway.server        (with PYTHONPATH=src)
    or simply:  python run.py

Endpoints:
    GET  /            live dashboard (open it in your browser)
    GET  /health      providers, circuit breakers and database
    POST /v1/chat     ask the AI      (needs X-API-Key header)
    POST /v1/mask     preview masking (needs X-API-Key header)
    GET  /v1/usage    your usage today (needs X-API-Key header)
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import get_settings
from .dashboard import render_dashboard
from .gateway import Gateway

MAX_BODY_BYTES = 64 * 1024


def make_handler(gateway: Gateway):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LLMGateway/1.0"

        def log_message(self, fmt, *args):  # quieter, one line per request
            print(f"{self.command} {self.path} -> {args[1] if len(args) > 1 else ''}")

        def _api_key(self) -> str | None:
            key = self.headers.get("X-API-Key")
            auth = self.headers.get("Authorization", "")
            if not key and auth.lower().startswith("bearer "):
                key = auth[7:]
            return key.strip() if key else None

        def _send(self, status: int, body, content_type: str = "application/json") -> None:
            data = body.encode("utf-8") if isinstance(body, str) else json.dumps(body, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict | None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                return None
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                return None
            return data if isinstance(data, dict) else None

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0].rstrip("/") or "/"
            try:
                if path in ("/", "/dashboard"):
                    _, health = gateway.health()
                    return self._send(200, render_dashboard(gateway.storage.stats_today(), health,
                                                              gateway.settings.timezone_offset_minutes), "text/html")
                if path == "/health":
                    return self._send(*gateway.health())
                if path == "/v1/usage":
                    return self._send(*gateway.usage(self._api_key()))
                return self._send(404, {"error": "Not found. See README for the endpoints."})
            except Exception as error:  # noqa: BLE001
                print(f"Error: {error!r}")
                return self._send(500, {"error": "Internal error"})

        def do_POST(self):  # noqa: N802
            path = self.path.split("?")[0].rstrip("/")
            body = self._read_json()
            if body is None:
                return self._send(400, {"error": "Body must be a JSON object (max 64 KB)."})
            try:
                if path == "/v1/chat":
                    return self._send(*gateway.chat(self._api_key(), body))
                if path == "/v1/mask":
                    return self._send(*gateway.mask_preview(self._api_key(), body))
                return self._send(404, {"error": "Not found. See README for the endpoints."})
            except Exception as error:  # noqa: BLE001
                print(f"Error: {error!r}")
                return self._send(500, {"error": "Internal error"})

    return Handler


class GatewayHTTPServer(ThreadingHTTPServer):
    request_queue_size = 128   # Python's default of 5 drops connections under load
    daemon_threads = True


def create_server(gateway: Gateway, host: str, port: int) -> ThreadingHTTPServer:
    return GatewayHTTPServer((host, port), make_handler(gateway))


def main() -> None:
    settings = get_settings()
    gateway = Gateway(settings)
    server = create_server(gateway, settings.host, settings.port)
    _, health = gateway.health()
    print(f"LLM Gateway running at http://{settings.host}:{settings.port}  (database: {health['database']})")
    for name, info in health["providers"].items():
        print(f"  {name:7} {'ready' if info['configured'] else 'no API key - will be skipped'}")
    print("Open the dashboard in your browser. Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
