"""Loopback-only, standard-library HTTP interface for the synthetic lab."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

from .runtime import Runtime
from .workflow import Conflict, Invalid, NotFound, SCENARIOS, canonical

WEB = Path(__file__).with_name("web")
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/app.css": ("app.css", "text/css")}
ITEM = re.compile(r"/api/runs/([0-9a-f]{32})(?:/(approve|reject|revise|step))?")
MAX_BODY = 4096


class LabServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, runtime: Runtime, port: int = 8789):
        self.runtime = runtime
        super().__init__(("127.0.0.1", port), Handler)


def fields(body: dict, expected: set[str]) -> None:
    if set(body) != expected:
        raise Invalid("Expected fields: " + ", ".join(sorted(expected)))


class Handler(BaseHTTPRequestHandler):
    server: LabServer

    def log_message(self, fmt, *args):
        # The application already has a journal; do not print request details.
        return

    def respond(self, status, data, mime="application/json"):
        payload = data if isinstance(data, bytes) else canonical(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise Invalid("Use application/json.")
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= MAX_BODY:
            raise Invalid("Expected a JSON document of 1–4096 bytes.")
        obj = json.loads(self.rfile.read(size))
        if not isinstance(obj, dict):
            raise Invalid("A JSON object is required.")
        return obj

    def handle_api(self):
        host = self.headers.get("Host")
        port = self.server.server_port
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return self.respond(403, {"error": "Use the loopback URL printed at startup."})
        if self.headers.get("Origin", "http://" + host) != "http://" + host:
            return self.respond(403, {"error": "Use this page's own origin."})
        route = urlsplit(self.path).path
        runtime = self.server.runtime
        match = ITEM.fullmatch(route)
        if self.command == "GET":
            if route in ASSETS:
                name, mime = ASSETS[route]
                return self.respond(200, (WEB / name).read_bytes(), mime)
            if route == "/api/runs":
                catalog = [{"id": key, "release": release} for key, (release, _) in SCENARIOS.items()]
                return self.respond(200, {"runs": runtime.recent(), "scenarios": catalog})
            if match and not match[2]:
                return self.respond(200, runtime.snapshot(match[1]))
        if self.command == "POST":
            if route == "/api/runs":
                data = self.body()
                fields(data, {"scenario", "command_id"})
                result = runtime.start(**data)
                return self.respond(200, {"result": result, "run": runtime.snapshot(result["id"])})
            if match and match[2]:
                rid, action = match.groups()
                data = self.body()
                if action == "step":
                    fields(data, {"fault"})
                    result = runtime.step(rid, data["fault"])
                else:
                    fields(data, {"revision", "digest", "command_id"})
                    result = runtime.decide(rid, action, **data)
                return self.respond(200, {"result": result, "run": runtime.snapshot(rid)})
        return self.respond(404, {"error": "Unknown route."})

    def do_GET(self):
        try:
            self.handle_api()
        except (ValueError, UnicodeError):
            self.respond(400, {"error": "Check the fields and format of the request."})
        except NotFound:
            self.respond(404, {"error": "Run not found."})
        except Conflict as error:
            self.respond(409, {"error": str(error)})
        except sqlite3.OperationalError:
            self.respond(503, {"error": "Storage unavailable. Check the local state directory."})

    do_POST = do_GET
