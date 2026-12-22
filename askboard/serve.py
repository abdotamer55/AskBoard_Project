# owner: C | http.server plus the UI in web/, /api/ask, /api/health, /api/history, /api/info (frontend contract)
"""The UI and the API the frontend talks to. Standard library only.

The page itself lives in `web/` as plain files: `index.html`, `styles.css` and
`app.js`, with the logo under `assets/` and the Cairo typeface under
`web/assets/fonts/`. This module serves them as they are, so the front end is
HTML and CSS a person can open and edit, not a string inside Python. Nothing is
loaded from the network: no framework, no CDN, no font request leaving the page.

GET  /                     web/index.html
GET  /styles.css /app.js   the rest of web/, and /assets/... from assets/ (then web/assets/)
POST /api/ask              {"question": "...", "project": "askboard"}  ->  PipelineResult
GET  /api/health
GET  /api/info             {"project": "...", "project_name": "Egypt Houses",
                           "project_title": "...", "suggestions": [...],
                           "cards": 6, "model": "mock (offline)"}
GET  /api/history?limit=20

Errors come back as {"error": "..."} with 400 or 500. A run that passes the
budget is a refusal (200, refusal_reason "budget_exceeded"), not an error.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import logging
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from askboard import cards as card_store
from askboard import pipeline
from askboard.project import load_project
from askboard.guardrails import validate
from askboard.guardrails.budget import BudgetExceeded
from askboard.lang import detect_language
from askboard.models import PipelineResult

__all__ = ["create_server", "main"]

_LOG = logging.getLogger("askboard.serve")
MAX_BODY = 16_384
MAX_QUESTION = 1_000
HISTORY_SIZE = 100

# askboard/serve.py -> askboard/ -> the repository root, where web/ and assets/ live.
_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = _ROOT / "web"
ASSETS_DIR = _ROOT / "assets"

# Only these get served, and only from web/ or assets/.
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".webmanifest": "application/manifest+json",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
}

# What the header pills show, in the words a person reads.
_MODEL_LABELS = {
    "": "mock (offline)",
    "mock": "mock (offline)",
    "offline": "mock (offline)",
    "test": "mock (offline)",
    "openai": "openai",
    "openai-compatible": "openai",
    "compatible": "openai",
    "gemini": "gemini",
    "google": "gemini",
}


def _static_file(url_path: str) -> Path | None:
    """Map a URL path to a file inside web/ (or assets/), or None.

    `/assets/...` is looked for in the repository's `assets/` first and then in
    `web/assets/`, where the page keeps the fonts it ships with. Anything outside
    those folders, any other file type and any missing file is None: the caller
    answers 404. The path is unquoted before it is resolved, so `%2e%2e` cannot
    walk out of a directory either.
    """
    path = unquote(url_path or "/")
    if path in ("", "/"):
        path = "/index.html"
    if path.startswith("/assets/"):
        rest = path[len("/assets/"):]
        roots = (ASSETS_DIR, WEB_DIR / "assets")
    else:
        rest = path.lstrip("/")
        roots = (WEB_DIR,)
    if not rest or rest.endswith("/"):
        return None
    for root in roots:
        candidate = (root / rest).resolve()
        try:
            candidate.relative_to(root.resolve())
        except ValueError:
            continue
        if candidate.suffix.lower() in STATIC_TYPES and candidate.is_file():
            return candidate
    return None


@functools.lru_cache(maxsize=1)
def _cards_summary() -> tuple[str, int]:
    """The project name and the card count, read once from data/cards."""
    try:
        loaded = card_store.load_cards()
    except Exception:  # noqa: BLE001 - a missing or broken card is not the UI's problem
        _LOG.exception("could not read the cards")
        return "askboard", 0
    return (loaded[0].project if loaded else "askboard"), len(loaded)


def info() -> dict:
    """What the page needs to label itself, without a second source of truth.

    `project` is the id the cards carry; the label the page shows comes from
    `data/project.yaml`, falling back to that id. The page reads all of it from
    here, so no dataset name is written into `web/`.
    """
    project, count = _cards_summary()
    label = load_project(fallback_slug=project)
    choice = (os.environ.get("ASKBOARD_LLM") or "mock").strip().lower()
    payload = {
        "project": project or label.slug,
        "project_name": label.name,
        "project_title": label.title,
        "suggestions": list(label.suggestions),
        "cards": count,
        "model": _MODEL_LABELS.get(choice, choice),
    }
    return payload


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

        def _send_file(self, path: Path) -> None:
            try:
                body = path.read_bytes()
            except OSError:  # deleted between the lookup and the read
                return self._send(404, {"error": "not found"})
            self.send_response(200)
            self.send_header("Content-Type", STATIC_TYPES[path.suffix.lower()])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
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
            if url.path == "/api/info":
                return self._send(200, info())
            if url.path == "/api/history":
                try:
                    limit = int(parse_qs(url.query).get("limit", ["20"])[0])
                except ValueError:
                    return self._send(400, {"error": "limit must be an integer"})
                limit = max(1, min(limit, HISTORY_SIZE))
                with lock:
                    return self._send(200, list(history)[-limit:][::-1])  # newest first
            page = _static_file(url.path)
            if page is not None:
                return self._send_file(page)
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


def _bind_address() -> tuple[str, int]:
    """Where to listen: the host's `PORT` first, then `ASKBOARD_PORT`, then 127.0.0.1:8000.

    A host that sets `PORT` (Render does, and defaults it to 10000) also expects
    the app to accept connections from outside its own box, so when `PORT` is
    set the default host becomes `0.0.0.0`. A local run keeps `127.0.0.1`, so
    the page is not on the network by accident.
    """
    port = int(os.environ.get("PORT") or os.environ.get("ASKBOARD_PORT") or "8000")
    host = os.environ.get("ASKBOARD_HOST") or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    return host, port


def main() -> None:
    host, port = _bind_address()
    stale = validate.warm()  # read the data once now, not during the first request
    if stale:
        print(f"warning: {stale} card(s) no longer match the data; run tools/build_cards.py --check")
    server = create_server(host, port)
    print(f"AskBoard on http://{host}:{server.server_address[1]}  (open it in a browser: POST /api/ask, GET /api/health, GET /api/info, GET /api/history)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
