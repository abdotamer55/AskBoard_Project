# owner: A (deploy) | the four routes in askboard/serve.py, as one WSGI app for Vercel
"""AskBoard on Vercel: `askboard/serve.py`'s API, as a WSGI application.

Vercel maps this file to `/api` and `vercel.json` sends every `/api/...`
request here with the original path intact, so the routes are the local
server's, unchanged:

    GET  /api/health           {"status": "ok"}
    GET  /api/info             the project label, the card count, the model
    GET  /api/history?limit=N  the questions this instance has answered
    POST /api/ask              {"question": "..."}  ->  PipelineResult

Same JSON, same status codes, same `{"error": "..."}` on 400 and 500, same
CORS header. This file holds no pipeline logic: it imports `info()`, the
budget refusal and the constants from `askboard.serve`, so there is one
implementation of each and the tests in `tests/test_vercel_wsgi.py` compare
this app against the same contract `tests/test_api_contract.py` holds the
local server to.

Two things a serverless host changes, and only these:

* The history is the memory of the instance that answered. It is empty after a
  cold start and it is not shared between instances. Nothing in the page
  depends on it (`web/app.js` never calls `/api/history`); the route stays so
  the API has the same shape it has locally.
* Nothing is written to disk. The cards, the CSV and the page are read from
  the deployment bundle, which is read-only; `data/vectors.json` is gitignored,
  so retrieval runs on BM25 alone, the documented fallback.

Run it locally the way the host runs it:

    python api/index.py        # http://127.0.0.1:8000, PORT overrides the port

The static files are served by Vercel itself (see `vercel.json`). The lookup
below is the local one, kept as a fallback so the app still answers if a
request for the page reaches the function.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import sys
import threading
import time
from collections import deque
from http.client import responses as _REASONS
from pathlib import Path
from urllib.parse import parse_qs

# api/index.py -> api/ -> the project root, where the `askboard` package lives.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from askboard import pipeline, serve  # noqa: E402
from askboard.guardrails import validate  # noqa: E402
from askboard.guardrails.budget import BudgetExceeded  # noqa: E402
from askboard.llm import ModelUnavailable  # noqa: E402

__all__ = ["app", "make_app"]

_LOG = logging.getLogger("askboard.vercel")

MAX_BODY = serve.MAX_BODY
MAX_QUESTION = serve.MAX_QUESTION
HISTORY_SIZE = serve.HISTORY_SIZE

_CORS = ("Access-Control-Allow-Origin", "*")
_ROUTES = {
    "/api/health": "health",
    "/api/info": "info",
    "/api/history": "history",
    "/api/ask": "ask",
}


def _respond(start_response, status: int, headers: list, body: bytes, method: str = "GET"):
    """Write one response. A HEAD keeps the headers and drops the body."""
    headers = [*headers, ("Content-Length", str(len(body)))]
    start_response(f"{status} {_REASONS.get(status, 'OK')}", headers)
    return [] if method == "HEAD" else [body]


def _json(start_response, status: int, payload, method: str = "GET"):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return _respond(
        start_response,
        status,
        [("Content-Type", "application/json; charset=utf-8"), _CORS],
        body,
        method,
    )


def _file(start_response, path: Path, method: str = "GET"):
    try:
        body = path.read_bytes()
    except OSError:  # gone between the lookup and the read
        return _json(start_response, 404, {"error": "not found"}, method)
    return _respond(
        start_response,
        200,
        [("Content-Type", serve.STATIC_TYPES[path.suffix.lower()]), ("Cache-Control", "no-cache"), _CORS],
        body,
        method,
    )


def make_app(runner=None):
    """Build the WSGI app. `runner` replaces `pipeline.run`, as in `serve.create_server`."""
    run = runner or pipeline.run
    history: deque = deque(maxlen=HISTORY_SIZE)
    lock = threading.Lock()

    def app(environ, start_response):
        method = (environ.get("REQUEST_METHOD") or "GET").upper()
        path = environ.get("PATH_INFO") or "/"
        query = environ.get("QUERY_STRING") or ""
        route = _ROUTES.get(path.rstrip("/") or "/")

        if method == "OPTIONS":
            return _respond(
                start_response,
                204,
                [
                    _CORS,
                    ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
                    ("Access-Control-Allow-Headers", "Content-Type"),
                ],
                b"",
                method,
            )

        if route == "health" and method in ("GET", "HEAD"):
            return _json(start_response, 200, {"status": "ok"}, method)

        if route == "info" and method in ("GET", "HEAD"):
            return _json(start_response, 200, serve.info(), method)

        if route == "history" and method in ("GET", "HEAD"):
            try:
                limit = int(parse_qs(query).get("limit", ["20"])[0])
            except ValueError:
                return _json(start_response, 400, {"error": "limit must be an integer"}, method)
            limit = max(1, min(limit, HISTORY_SIZE))
            with lock:
                return _json(start_response, 200, list(history)[-limit:][::-1], method)

        if route == "ask" and method == "POST":
            return _ask(environ, start_response, method, run, history, lock)

        page = serve._static_file(path)
        if page is not None and method in ("GET", "HEAD"):
            return _file(start_response, page, method)
        return _json(start_response, 404, {"error": "not found"}, method)

    return app


def _ask(environ, start_response, method: str, run, history: deque, lock: threading.Lock):
    """POST /api/ask: the same checks, the same answers and the same errors as the local server."""
    try:
        length = int(environ.get("CONTENT_LENGTH") or "0")
        if not 0 < length <= MAX_BODY:
            return _json(start_response, 400, {"error": "body is empty or too large"}, method)
        stream = environ.get("wsgi.input")
        raw = stream.read(length) if stream is not None else b""
        payload = json.loads(raw.decode("utf-8"))
        question = payload["question"]
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        return _json(start_response, 400, {"error": 'send JSON like {"question": "..."}'}, method)

    if not isinstance(question, str) or not question.strip():
        return _json(start_response, 400, {"error": "question must be a non-empty string"}, method)
    if len(question) > MAX_QUESTION:
        return _json(start_response, 400, {"error": f"question is longer than {MAX_QUESTION} characters"}, method)

    try:
        try:
            result = run(question.strip())
        except BudgetExceeded as exc:
            result = serve._budget_refusal(exc, question)
    except ModelUnavailable as exc:
        # Every model in the chain failed. Its message is the user's own Arabic
        # sentence, with no provider text and no key in it.
        _LOG.warning("model unavailable: %s", exc)
        return _json(start_response, 503, {"error": str(exc)}, method)
    except Exception:  # noqa: BLE001 - never show internals to the client
        _LOG.exception("pipeline failed")
        return _json(start_response, 500, {"error": "internal error"}, method)

    body = dataclasses.asdict(result)
    with lock:
        history.append({"question": question.strip(), "time": int(time.time()), **body})
    return _json(start_response, 200, body, method)


app = make_app()

# Read the data once at start-up, not during the first question, and say what is
# stale the way `serve.main` does. A failure here is not fatal: the routes still
# answer, and `/api/health` still reports.
try:
    _stale = validate.warm()
    if _stale:
        _LOG.warning("%s card(s) no longer match the data; run tools/build_cards.py --check", _stale)
except Exception:  # noqa: BLE001
    _LOG.exception("could not read the cards at start-up")


# Say which retrieval this function is running on. The build step runs
# tools/build_cards.py, which writes data/vectors.json when the model answers;
# when it cannot, the deploy still ships and retrieval is BM25 alone, which is
# the documented fallback rather than a broken deploy. This line is how that
# shows up in the runtime logs instead of staying invisible.
try:
    from askboard import embed
    from askboard.cards import load_cards
    from askboard.llm import get_llm

    _store = embed.load_vectors()
    _embedder = getattr(get_llm(), "name", "")
    if embed.vectors_are_current(_store, load_cards(), _embedder):
        _LOG.info(
            "retrieval: %s card vectors, model %s, dim %s",
            _store.get("cards"), _store.get("model"), _store.get("dim"),
        )
    else:
        _LOG.warning(
            "retrieval: BM25 alone (%s store, embedder %s)",
            "no" if not _store else "stale",
            _embedder,
        )
except Exception:  # noqa: BLE001 - a diagnostic must never stop the app
    _LOG.exception("could not read the vector store at start-up")


if __name__ == "__main__":  # a local run of the same app, for a check before deploying
    from wsgiref.simple_server import make_server

    _port = int(os.environ.get("PORT") or "8000")
    print(f"AskBoard (WSGI) on http://127.0.0.1:{_port}")
    make_server("127.0.0.1", _port, app).serve_forever()
