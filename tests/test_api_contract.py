# owner: C | POST /api/ask returns the same keys as PipelineResult (frontend contract)
import dataclasses
import json
import threading
import unittest
import urllib.error
import urllib.request

from askboard import serve
from askboard.guardrails.budget import BudgetExceeded
from askboard.llm import MODEL_UNAVAILABLE_AR as ModelUnavailableMessage
from askboard.llm import MockLLM, ModelUnavailable
from askboard.models import PipelineResult
from askboard import pipeline

KEYS = {f.name for f in dataclasses.fields(PipelineResult)}


def offline_run(question):
    return pipeline.run(question, llm=MockLLM())


class ApiTests(unittest.TestCase):
    runner = staticmethod(offline_run)

    @classmethod
    def setUpClass(cls):
        cls.server = serve.create_server("127.0.0.1", 0, runner=cls.runner)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def call(self, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_ask_returns_exactly_the_pipeline_result_keys(self):
        status, body = self.call("/api/ask", {"question": "What is the median asking price across the market?", "project": "askboard"})
        self.assertEqual(status, 200)
        self.assertEqual(set(body), KEYS)
        self.assertEqual(body["citations"], ["HS-001"])
        self.assertFalse(body["refused"])

    def test_arabic_survives_the_round_trip(self):
        status, body = self.call("/api/ask", {"question": "إيه وسيط سعر المتر للشقق؟"})
        self.assertEqual(status, 200)
        self.assertIn("حسب الكارت", body["answer"])

    def test_refusal_and_clarification_use_the_same_shape(self):
        _, refusal = self.call("/api/ask", {"question": "Who is the best player?"})
        self.assertEqual((set(refusal), refusal["refused"]), (KEYS, True))
        _, ask = self.call("/api/ask", {"question": "إيه الوضع في السوق؟"})
        self.assertEqual((set(ask), ask["needs_clarification"]), (KEYS, True))

    def test_bad_requests_are_400_with_an_error_key(self):
        for raw in (b"not json", b"[]", b'{"question": ""}', b'{"question": 5}', b'{"q": "x"}', b"", b'{"question": "' + b"x" * 1001 + b'"}'):
            status, body = self.call("/api/ask", raw=raw)
            self.assertEqual(status, 400, raw[:20])
            self.assertEqual(list(body), ["error"])

    def test_health_history_and_unknown_path(self):
        self.assertEqual(self.call("/api/health"), (200, {"status": "ok"}))
        self.call("/api/ask", {"question": "What is the median asking price across the market?"})
        status, history = self.call("/api/history?limit=1")
        self.assertEqual(status, 200)
        self.assertEqual(len(history), 1)
        self.assertTrue(KEYS <= set(history[0]) and "question" in history[0])
        self.assertEqual(self.call("/api/history?limit=x")[0], 400)
        self.assertEqual(self.call("/nope")[0], 404)


class ApiErrorTests(unittest.TestCase):
    def serve_with(self, runner):
        server = serve.create_server("127.0.0.1", 0, runner=runner)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        return f"http://127.0.0.1:{server.server_address[1]}/api/ask"

    def post(self, url):
        req = urllib.request.Request(url, data=b'{"question": "x"}', headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    def test_the_budget_refusal_is_in_the_language_of_the_question(self):
        def over(question):
            raise BudgetExceeded("tokens", 2, 6100)
        req = urllib.request.Request(self.serve_with(over), data=json.dumps({"question": "إيه وسيط السعر؟"}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        self.assertIn("ميزانية", body["answer"])

    def test_a_crash_is_a_500_that_hides_the_details(self):
        def boom(question):
            raise RuntimeError("secret internals")
        status, body = self.post(self.serve_with(boom))
        self.assertEqual((status, body), (500, {"error": "internal error"}))

    def test_every_model_failing_is_the_arabic_message_not_internal_error(self):
        def unavailable(question):
            raise ModelUnavailable(ModelUnavailableMessage)
        status, body = self.post(self.serve_with(unavailable))
        self.assertEqual(status, 503)
        self.assertEqual(body, {"error": ModelUnavailableMessage})
        self.assertIn("جرّب", body["error"])

    def test_budget_exceeded_is_a_refusal_not_an_error(self):
        def over(question):
            raise BudgetExceeded("tokens", 2, 6100)
        status, body = self.post(self.serve_with(over))
        self.assertEqual(status, 200)
        self.assertEqual((set(body), body["refused"], body["refusal_reason"]), (KEYS, True, "budget_exceeded"))


if __name__ == "__main__":
    unittest.main()
