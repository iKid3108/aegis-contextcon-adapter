"""HTTP service wrapping the Meko adapter (Fly.io runtime, Diki 20 Dec 2026).

Endpoints:
- GET  /health     public; liveness + whether MEKO_API_KEY is configured
                   (boolean only, never the value).
- POST /decisions  append-only decision record -> Meko memory_add.
                   Requires header X-Aegis-Token == AEGIS_API_TOKEN env;
                   503 when the token env is unset (fail closed).
- GET  /decisions/search?q=...  same auth; memory_search via adapter.

No update/delete endpoint exists by design (append-only layer).
Stdlib only. Binds 0.0.0.0:$PORT (default 8080).
"""
from __future__ import annotations

import hmac
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from meko_adapter import AppendOnlyViolation, MekoClient, MekoError

_client = None


def client() -> MekoClient:
    global _client
    if _client is None:
        _client = MekoClient()
    return _client


def authorized(headers) -> bool:
    expected = os.environ.get("AEGIS_API_TOKEN", "")
    if not expected:
        return False
    given = headers.get("X-Aegis-Token", "")
    return hmac.compare_digest(given, expected)


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # keep logs free of headers/secrets
        print("%s %s" % (self.command, urlparse(self.path).path), flush=True)

    def do_GET(self):
        enqueued_at = time.monotonic()  # 90s cap counts from arrival
        parsed = urlparse(self.path)
        if parsed.path in ("/health", "/"):
            self._send(200, {
                "ok": True,
                "service": "aegis-contextcon-adapter",
                "meko_key_configured": bool(os.environ.get("MEKO_API_KEY")),
                "write_auth_configured": bool(os.environ.get("AEGIS_API_TOKEN")),
            })
            return
        if parsed.path == "/decisions/search":
            if not os.environ.get("AEGIS_API_TOKEN"):
                self._send(503, {"error": "AEGIS_API_TOKEN not configured"})
                return
            if not authorized(self.headers):
                self._send(401, {"error": "unauthorized"})
                return
            query = (parse_qs(parsed.query).get("q") or [""])[0]
            if not query:
                self._send(400, {"error": "q is required"})
                return
            try:
                self._send(200, {"results": client().search_decisions(
                    query, enqueued_at=enqueued_at)})
            except MekoError as exc:
                self._send(502, {"error": str(exc)})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        enqueued_at = time.monotonic()  # 90s cap counts from arrival
        parsed = urlparse(self.path)
        if parsed.path != "/decisions":
            self._send(404, {"error": "not found"})
            return
        if not os.environ.get("AEGIS_API_TOKEN"):
            self._send(503, {"error": "AEGIS_API_TOKEN not configured"})
            return
        if not authorized(self.headers):
            self._send(401, {"error": "unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self._send(400, {"error": "invalid JSON"})
            return
        actor = str(data.get("actor") or "").strip()
        decision = str(data.get("decision") or "").strip()
        if not actor or not decision:
            self._send(400, {"error": "actor and decision are required"})
            return
        try:
            record = client().append_decision(
                actor=actor,
                decision=decision,
                rationale=str(data.get("rationale") or ""),
                supersedes=data.get("supersedes") or None,
                seed=bool(data.get("seed")),
                enqueued_at=enqueued_at,
            )
        except AppendOnlyViolation as exc:
            self._send(403, {"error": str(exc)})
            return
        except MekoError as exc:
            self._send(502, {"error": str(exc)})
            return
        self._send(201, {"record": record, "p50_ms": client().p50_ms()})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
