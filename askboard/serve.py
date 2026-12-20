# owner: C | http.server plus /api/ask, /api/health, /api/history (frontend contract)
"""The API the frontend talks to. Standard library only.

POST /api/ask      {"question": "...", "project": "askboard"}  ->  PipelineResult
GET  /api/health
GET  /api/history?limit=20

Errors come back as {"error": "..."} with 400 or 500. A run that passes the
budget is a refusal (200, refusal_reason "budget_exceeded"), not an error.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from askboard import pipeline
from askboard.guardrails import validate
from askboard.guardrails.budget import BudgetExceeded
from askboard.lang import detect_language
from askboard.models import PipelineResult

__all__ = ["create_server", "main"]

_LOG = logging.getLogger("askboard.serve")
MAX_BODY = 16_384
MAX_QUESTION = 1_000
HISTORY_SIZE = 100


_BUDGET_TEXT = {
    "en": "I can't answer that within the budget, so I won't guess.",
    "ar": "مقدرتش أجاوب في حدود الميزانية، ومش هخمّن.",
}


def _budget_refusal(exc: BudgetExceeded, question: str = "") -> PipelineResult:
    text = _BUDGET_TEXT.get(detect_language(question), _BUDGET_TEXT["en"])
    return PipelineResult(text, [], True,
                          "budget_exceeded", False, exc.rounds, exc.tokens, [])


def create_server(host: str = "127.0.0.1", port: int = 0, runner=None) -> ThreadingHTTPServer:
    """Build the server (port 0 picks a free one). `runner` replaces pipeline.run in tests."""
    run = runner or pipeline.run
    history: deque = deque(maxlen=HISTORY_SIZE)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        server_version = "AskBoard"

        def log_message(self, fmt, *args):  # quiet by default
            _LOG.info("%s " + fmt, self.address_string(), *args)

        def _send(self, status: int, payload) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/api/health":
                return self._send(200, {"status": "ok"})
            if url.path == "/api/history":
                try:
                    limit = int(parse_qs(url.query).get("limit", ["20"])[0])
                except ValueError:
                    return self._send(400, {"error": "limit must be an integer"})
                limit = max(1, min(limit, HISTORY_SIZE))
                with lock:
                    return self._send(200, list(history)[-limit:][::-1])  # newest first
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if urlparse(self.path).path != "/api/ask":
                return self._send(404, {"error": "not found"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY:
                    return self._send(400, {"error": "body is empty or too large"})
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                question = payload["question"]
            except (ValueError, KeyError, TypeError, UnicodeDecodeError):
                return self._send(400, {"error": 'send JSON like {"question": "..."}'})
            if not isinstance(question, str) or not question.strip():
                return self._send(400, {"error": "question must be a non-empty string"})
            if len(question) > MAX_QUESTION:
                return self._send(400, {"error": f"question is longer than {MAX_QUESTION} characters"})
            try:
                try:
                    result = run(question.strip())
                except BudgetExceeded as exc:
                    result = _budget_refusal(exc, question)
            except Exception:  # noqa: BLE001 - never show internals to the client
                _LOG.exception("pipeline failed")
                return self._send(500, {"error": "internal error"})
            body = dataclasses.asdict(result)
            with lock:
                history.append({"question": question.strip(), "time": int(time.time()), **body})
            self._send(200, body)

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    host = os.environ.get("ASKBOARD_HOST", "127.0.0.1")
    port = int(os.environ.get("ASKBOARD_PORT", "8000"))
    stale = validate.warm()  # read the data once now, not during the first request
    if stale:
        print(f"warning: {stale} card(s) no longer match the data; run tools/build_cards.py --check")
    server = create_server(host, port)
    print(f"AskBoard API on http://{host}:{server.server_address[1]}  (POST /api/ask, GET /api/health, GET /api/history)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
