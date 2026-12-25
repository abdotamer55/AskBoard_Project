# owner: A (deploy) | the Vercel entrypoint answers exactly what askboard/serve.py answers
"""The deployed app is the local API, so it is held to the local API's contract.

`tests/test_api_contract.py` and `tests/test_web_static.py` test the server in
`askboard/serve.py`. This file runs the same checks against `api/index.py`, the
WSGI application Vercel loads, so the two cannot drift apart quietly: a route,
a status code or a JSON key that changes in one and not the other fails here.

The last class checks `vercel.json` itself: every rewrite has to land on a file
that exists in the repository, or the deployment serves a 404 for the page, the
stylesheet, the script or the typeface.
"""

import dataclasses
import importlib.util
import inspect
import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, make_server

from askboard import pipeline
from askboard.guardrails.budget import BudgetExceeded
from askboard.llm import MODEL_UNAVAILABLE_AR, MockLLM, ModelUnavailable
from askboard.models import PipelineResult

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "api" / "index.py"
CONFIG = ROOT / "vercel.json"
KEYS = {f.name for f in dataclasses.fields(PipelineResult)}


def load_entry():
    """Import `api/index.py` the way the host does: by path, as a module named by the file."""
    spec = importlib.util.spec_from_file_location("askboard_vercel_entry", ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Quiet(WSGIRequestHandler):
    def log_message(self, *args):  # the tests do not need the access log
        pass


def serve(app):
    """Run a WSGI app on a free port, the way the local server is run in the other tests."""
    server = make_server("127.0.0.1", 0, app, handler_class=_Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class EntryPointTests(unittest.TestCase):
    """What the host looks for in `api/index.py` before it can call it."""

    def test_the_module_exposes_a_wsgi_callable(self):
        entry = load_entry()
        self.assertTrue(callable(entry.app))
        # Vercel tells a WSGI app from an ASGI one by the number of arguments.
        positional = [
            parameter
            for parameter in inspect.signature(entry.app).parameters.values()
            if parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
        ]
        self.assertEqual(len(positional), 2)

    def test_a_request_without_an_environ_still_answers(self):
        app = load_entry().make_app()
        seen = {}

        def start_response(status, headers):
            seen["status"] = status
            seen["headers"] = dict(headers)

        body = b"".join(app({"REQUEST_METHOD": "GET", "PATH_INFO": "/api/health"}, start_response))
        self.assertEqual(seen["status"], "200 OK")
        self.assertEqual(json.loads(body), {"status": "ok"})


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        entry = load_entry()
        cls.app = entry.make_app(runner=lambda question: pipeline.run(question, llm=MockLLM()))
        cls.server, cls.base = serve(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def call(self, path, body=None, raw=None, method=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        request = urllib.request.Request(
            self.base + path, data=data, headers={"Content-Type": "application/json"}, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, response.headers.get("Content-Type", ""), response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers.get("Content-Type", ""), error.read()

    def payload(self, path, body=None, raw=None):
        status, content_type, raw_body = self.call(path, body=body, raw=raw)
        self.assertIn("application/json", content_type, path)
        return status, json.loads(raw_body.decode("utf-8"))

    # --- the four routes ---------------------------------------------------

    def test_health_is_the_same_answer_as_the_local_server(self):
        self.assertEqual(self.payload("/api/health"), (200, {"status": "ok"}))

    def test_info_labels_the_page_from_the_data(self):
        status, body = self.payload("/api/info")
        self.assertEqual(status, 200)
        self.assertEqual(
            set(body), {"project", "project_name", "project_title", "suggestions", "cards", "model"}
        )
        self.assertEqual(body["cards"], 6)
        self.assertTrue(body["project"])

    def test_ask_returns_exactly_the_pipeline_result_keys(self):
        status, body = self.payload(
            "/api/ask", {"question": "What is the median asking price across the market?", "project": "askboard"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(set(body), KEYS)
        self.assertEqual(body["citations"], ["HS-001"])
        self.assertFalse(body["refused"])

    def test_arabic_survives_the_round_trip(self):
        status, body = self.payload("/api/ask", {"question": "إيه وسيط سعر المتر للشقق؟"})
        self.assertEqual(status, 200)
        self.assertIn("حسب الكارت", body["answer"])

    def test_refusal_and_clarification_use_the_same_shape(self):
        _, refusal = self.payload("/api/ask", {"question": "Who is the best player?"})
        self.assertEqual((set(refusal), refusal["refused"]), (KEYS, True))
        _, ask = self.payload("/api/ask", {"question": "إيه الوضع في السوق؟"})
        self.assertEqual((set(ask), ask["needs_clarification"]), (KEYS, True))

    def test_bad_requests_are_400_with_an_error_key(self):
        for raw in (
            b"not json",
            b"[]",
            b'{"question": ""}',
            b'{"question": 5}',
            b'{"q": "x"}',
            b"",
            b'{"question": "' + b"x" * 1001 + b'"',
        ):
            status, body = self.payload("/api/ask", raw=raw)
            self.assertEqual(status, 400, raw[:20])
            self.assertEqual(list(body), ["error"])

    def test_history_returns_what_this_instance_answered(self):
        self.payload("/api/ask", {"question": "What is the median asking price across the market?"})
        status, history = self.payload("/api/history?limit=1")
        self.assertEqual(status, 200)
        self.assertEqual(len(history), 1)
        self.assertTrue(KEYS <= set(history[0]) and "question" in history[0])
        self.assertEqual(self.payload("/api/history?limit=x")[0], 400)

    def test_a_get_on_a_post_route_and_a_post_on_a_get_route_are_404(self):
        self.assertEqual(self.payload("/api/ask")[0], 404)
        self.assertEqual(self.payload("/api/health", {"question": "x"})[0], 404)

    def test_unknown_paths_are_404_json(self):
        for path in ("/nope", "/api/nope", "/askboard/serve.py", "/data/egypt_houses.csv"):
            status, body = self.payload(path)
            self.assertEqual(status, 404, path)
            self.assertEqual(body, {"error": "not found"}, path)

    def test_head_keeps_the_headers_and_drops_the_body(self):
        status, content_type, body = self.call("/api/health", method="HEAD")
        self.assertEqual(status, 200)
        self.assertIn("application/json", content_type)
        self.assertEqual(body, b"")

    def test_options_is_the_same_cors_preflight(self):
        status, _, body = self.call("/api/ask", method="OPTIONS")
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")


class ApiErrorTests(unittest.TestCase):
    def app_with(self, runner):
        server, base = serve(load_entry().make_app(runner=runner))
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        return base

    def post(self, base, question="x"):
        request = urllib.request.Request(
            base + "/api/ask",
            data=json.dumps({"question": question}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_a_crash_is_a_500_that_hides_the_details(self):
        def boom(question):
            raise RuntimeError("secret internals")

        self.assertEqual(self.post(self.app_with(boom)), (500, {"error": "internal error"}))

    def test_every_model_failing_is_the_arabic_message_not_internal_error(self):
        def unavailable(question):
            raise ModelUnavailable(MODEL_UNAVAILABLE_AR)

        status, body = self.post(self.app_with(unavailable))
        self.assertEqual(status, 503)
        self.assertEqual(body, {"error": MODEL_UNAVAILABLE_AR})

    def test_budget_exceeded_is_a_refusal_in_the_language_of_the_question(self):
        def over(question):
            raise BudgetExceeded("tokens", 2, 6100)

        status, body = self.post(self.app_with(over), question="إيه وسيط السعر؟")
        self.assertEqual(status, 200)
        self.assertEqual((set(body), body["refused"], body["refusal_reason"]), (KEYS, True, "budget_exceeded"))
        self.assertIn("ميزانية", body["answer"])


class StaticFallbackTests(unittest.TestCase):
    """Vercel serves the page itself; the function can still answer if a request reaches it."""

    @classmethod
    def setUpClass(cls):
        cls.server, cls.base = serve(load_entry().make_app())

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=20) as response:
                return response.status, response.headers.get("Content-Type", ""), response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers.get("Content-Type", ""), error.read()

    def test_the_page_its_files_and_the_typeface(self):
        status, content_type, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", content_type)
        self.assertIn('<html lang="ar" dir="rtl">', body.decode("utf-8"))

        for path, wanted in (
            ("/styles.css", "text/css"),
            ("/app.js", "javascript"),
            ("/assets/askboard-icon.svg", "image/svg+xml"),
        ):
            status, content_type, body = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertIn(wanted, content_type, path)
            self.assertTrue(body.strip(), path)

        for name in ("cairo-arabic.woff2", "cairo-latin.woff2", "cairo-latin-ext.woff2"):
            status, content_type, body = self.get("/assets/fonts/" + name)
            self.assertEqual(status, 200, name)
            self.assertIn("font/woff2", content_type, name)
            self.assertEqual(body[:4], b"wOF2", name)

    def test_a_path_cannot_walk_out_of_the_two_folders(self):
        for path in ("/../askboard/serve.py", "/%2e%2e/askboard/serve.py", "/assets/../askboard/serve.py"):
            status, _, body = self.get(path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(b"import", body, path)


class VercelConfigTests(unittest.TestCase):
    """`vercel.json` has to land every URL the page asks for on a file in the repository."""

    @classmethod
    def setUpClass(cls):
        cls.config = json.loads(CONFIG.read_text(encoding="utf-8"))
        cls.rewrites = cls.config.get("rewrites", [])

    def resolve(self, path):
        """Where Vercel looks: the first matching rewrite, then the file itself."""
        for rule in self.rewrites:
            source, destination = rule["source"], rule["destination"]
            if source.endswith("/:path*"):
                prefix = source[: -len("/:path*")]
                if path == prefix or path.startswith(prefix + "/"):
                    rest = path[len(prefix):].lstrip("/")
                    return destination.replace(":path*", rest)
                continue
            if path == source:
                return destination
        return path

    def test_the_api_goes_to_the_function_and_the_function_is_there(self):
        api = [rule for rule in self.rewrites if rule["source"].startswith("/api/")]
        self.assertEqual(len(api), 1)
        self.assertEqual(api[0]["destination"], "/api")
        self.assertTrue(ENTRY.is_file())

    def test_every_url_the_page_asks_for_lands_on_a_file(self):
        page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        urls = {"/"} | set(_urls(page, css))
        self.assertGreaterEqual(len(urls), 5)
        for url in sorted(urls):
            target = self.resolve(url)
            self.assertTrue((ROOT / target.lstrip("/")).is_file(), f"{url} -> {target}")

    def test_nothing_else_is_rewritten(self):
        # A rewrite the page does not ask for is a route nobody meant to add.
        self.assertEqual(
            sorted(rule["source"] for rule in self.rewrites),
            sorted(["/api/:path*", "/", "/styles.css", "/app.js", "/assets/fonts/:path*"]),
        )


def _urls(*documents):
    """Every same-origin URL the page loads: href/src attributes and the CSS `url()`s."""
    import re

    found = []
    for text in documents:
        found += re.findall(r'(?:href|src)="(/[^"]+)"', text)
        found += re.findall(r'url\("(/[^"]+)"\)', text)
    return found


if __name__ == "__main__":
    unittest.main()
