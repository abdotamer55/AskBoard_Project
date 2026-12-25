# owner: B | MockLLM, OpenAI-compatible and Gemini providers behind complete() (contract 7)
"""The model, behind one interface (contract 7).

Contract 7 is two methods and nothing else:

    complete(system, user, max_tokens=800) -> str
    embed(texts) -> list[list[float]]

Three implementations:

* :class:`MockLLM` - offline, deterministic, and grounded. It answers from the
  prompt it is handed: it finds the cards in it, cites the top one, and repeats
  a number or a line that is in that card. Nothing is canned, so a test can
  show the number in the answer came from the prompt, and the Critic's "the
  number is in the cited card" rule has something real to check. CI needs no
  network, so this is the default.
* :class:`OpenAICompatibleLLM` - any ``/chat/completions`` + ``/embeddings``
  endpoint, which covers OpenAI itself and the compatible servers.
* :class:`GeminiLLM` - Google's ``generateContent`` + ``embedContent``.

Rules the three share:

* the key comes from the environment, never from a literal in this file;
* importing this module opens no connection - a provider touches the network
  only when it is called;
* the chat model id comes from the environment too, because model ids are
  retired on a schedule that has nothing to do with this repo. Embedding model
  ids are long lived, so those have a default you can override.

Nothing here is imported by the pipeline yet: lane B picks the provider in
``llm.py`` and lane C builds the pipeline around it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterable, Sequence

__all__ = [
    "GeminiLLM",
    "MockLLM",
    "ModelUnavailable",
    "OpenAICompatibleLLM",
    "Transport",
    "get_llm",
    "redact",
]

# A transport takes (url, payload, headers, timeout) and returns the decoded
# JSON body. Tests pass a fake one, which is how the providers are checked
# without a network.
Transport = Callable[[str, dict, dict, float], dict]

_LOG = logging.getLogger("askboard.llm")

_CARD_ID = re.compile(r"\b[A-Z][A-Z0-9]{1,5}-\d{2,4}\b")
_ARABIC = re.compile(r"[\u0600-\u06FF]")
_DIGIT = re.compile(r"\d")
# A card's section label is not part of the sentence: "Statement: the median is"
# should be quoted as "the median is".
_LABEL = re.compile(r"^(?:statement|evidence|method|so what|answer|note)\s*:\s*", re.IGNORECASE)

# Gemini's text-only embedding model, checked against the API docs on
# 2026-12-10 (the multimodal one is gemini-embedding-2). Override with
# GEMINI_EMBED_MODEL when it moves.
_GEMINI_EMBED_DEFAULT = "gemini-embedding-001"
_OPENAI_EMBED_DEFAULT = "text-embedding-3-small"


# ---------------------------------------------------------------------------
# Gemini's fallback chain
# ---------------------------------------------------------------------------

# The Gemini API answers HTTP 503 "high demand" when one model is busy, while
# another model answers at once. Waiting on the busy one is what the deployed
# demo's user saw as an endless load, so complete() walks a short chain: the
# primary model from GEMINI_MODEL first, then these.
#
# Every id below was checked against the model list at
# https://ai.google.dev/gemini-api/docs/models on 2026-12-25. Model ids are
# retired on a schedule that has nothing to do with this repo, so
# GEMINI_FALLBACK_MODELS (comma-separated; "none" turns the chain off) is the
# override for when one of them moves.
_GEMINI_FALLBACK_DEFAULT = (
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
)

# One model gets this long before the next one is tried, and the whole chain
# gets the budget, so the user waits at most that long for an answer or a clear
# error instead of the old 60s stall. Both stay under the serverless function's
# limit.
GEMINI_ATTEMPT_TIMEOUT = 12.0
GEMINI_TOTAL_BUDGET = 30.0

# Shown to the user when every model in the chain failed. It says what happened
# and what to do, and it carries no provider text, no URL and no key.
MODEL_UNAVAILABLE_AR = (
    "الخدمة مشغولة دلوقتي ومقدرتش أجاوب على سؤالك. جرّب تسأل تاني بعد شوية."
)


class ModelUnavailable(RuntimeError):
    """Every model in the chain failed, so there is no answer to give.

    The message is safe to show to the user: it is MODEL_UNAVAILABLE_AR, with
    nothing from the provider in it. The per-model failures are logged by the
    provider instead, with the key taken out (see :func:`redact`).
    """


# ---------------------------------------------------------------------------
# The offline mock
# ---------------------------------------------------------------------------


class MockLLM:
    """A deterministic model that answers out of the prompt it was given.

    How it answers: the card ids in the prompt, in the order they appear, are
    the retrieved cards. The first one is the top card. Inside that card's slice
    of the prompt it takes the first line that carries a number (a card's
    evidence line, typically) and answers with that line, citing the id. If the
    card has no number it takes its first line. If the prompt holds no card at
    all it says the cards do not cover the question and cites nothing, because
    a citation it made up would be worse than none.

    The language of the question decides the language of the sentence around
    the quote: Arabic in, Arabic out. When the card carries an ``Arabic (AR):``
    block and the question is in Arabic, the quote comes from that block, so an
    Arabic answer is Arabic end to end and still a line of the prompt.
    """

    name = "mock"

    def __init__(self, dim: int = 128) -> None:
        self.dim = dim
        self.calls: list[dict[str, Any]] = []

    # -- contract 7 --------------------------------------------------------

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        self.calls.append({"system": system, "user": user, "max_tokens": max_tokens})
        prompt = f"{system}\n{user}"
        language = "ar" if _ARABIC.search(_question_text(user)) else "en"
        card_id, line = _top_card_line(prompt, user or "", language)
        if card_id is None:
            answer = "الكروت مش مغطية السؤال ده." if language == "ar" else "The cards do not cover that question."
        elif language == "ar":
            answer = f"حسب الكارت {card_id}: {line}"
        else:
            answer = f"{card_id} says: {line}"
        return _clip(answer, max_tokens)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    # -- internals ---------------------------------------------------------

    def _vector(self, text: str) -> list[float]:
        """A fixed vector per text: one hashed bucket per token, then L2.

        hashlib rather than hash(), because hash() is salted per process and a
        vector that changes between runs is useless for a saved index.
        """
        vector = [0.0] * self.dim
        for token in re.findall(r"[\w\u0600-\u06FF]+", (text or "").lower()):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign * (1.0 + digest[5] / 255.0)
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:
            vector[0] = 1.0
            return vector
        return [value / norm for value in vector]


def _question_text(user: str) -> str:
    """The question inside the prompt, or the whole message when there is none.

    اللغة بتتحدد من السؤال مش من الكروت: الكارت ممكن يكون فيه بلوك عربي حتي
    لو السؤال إنجليزي، وساعتها الإجابة الإنجليزي متبقاش عربي.
    """
    match = re.search(r"<question>(.*?)</question>", user or "", re.S)
    return match.group(1) if match else (user or "")


def _top_card_line(prompt: str, user: str, language: str = "en") -> tuple[str | None, str]:
    """The first card id in the prompt and the line to quote from that card.

    When the question is in Arabic and the card carries Arabic text (its
    ``Arabic (AR):`` block), the line is taken from that Arabic text, so an
    Arabic answer quotes the card in Arabic instead of mixing an Arabic
    sentence with an English quote. It is still a line from the prompt, so the
    answer stays grounded.
    """
    for text in (user, prompt):
        matches = list(_CARD_ID.finditer(text))
        if not matches:
            continue
        first = matches[0]
        end = len(text)
        for other in matches[1:]:
            if other.group(0) != first.group(0):
                end = other.start()
                break
        slice_ = text[first.end() : end]
        line = _pick_line(slice_, language)
        return first.group(0), line or ""
    return None, ""


def _pick_line(slice_: str, language: str = "en") -> str | None:
    """One line of a card slice: the first with a number, in the asked language."""
    lines = [
        _LABEL.sub("", raw.strip().lstrip("-*#> ").strip())
        for raw in slice_.splitlines()
    ]
    lines = [line for line in lines if len(line) >= 8]
    if language == "ar":
        arabic = [line for line in lines if _ARABIC.search(line)]
        for line in arabic:
            if _DIGIT.search(line):
                return _shorten(line)
        if arabic:
            return _shorten(arabic[0])
    for line in lines:
        if _DIGIT.search(line):
            return _shorten(line)
    return _shorten(lines[0]) if lines else None


def _shorten(text: str, limit: int = 220) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    return (cut[:space] if space > 40 else cut).rstrip(",;:") + "..."


def _clip(answer: str, max_tokens: int) -> str:
    budget = max(1, int(max_tokens)) * 4
    if len(answer) <= budget:
        return answer
    return answer[:budget].rstrip()


# ---------------------------------------------------------------------------
# HTTP, shared by the two real providers
# ---------------------------------------------------------------------------


# A 429 or a 5xx is the provider asking to be called again, not a bad request, so it
# is retried a couple of times with a short backoff before the call is called failed.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 0.5
MAX_RETRY_AFTER = 5.0


# A secret must never reach a log line or an error body. One 503 that carried
# the request back put a key into the host's log in plain text, so every error
# text this module builds goes through `redact`. It knows the key value itself,
# Google's AIza-prefixed keys, and the `key=` / `api_key=` / `token=` shape.
_KEY_IN_TEXT = re.compile(
    r"(?i)\b(api[_-]?key|key|token|authorization)(\s*[=:]\s*)[^\s&,'\"]+"
)
_GOOGLE_KEY = re.compile(r"AIza[0-9A-Za-z_\-]{10,}")


def redact(text: object, *secrets: str) -> str:
    """`text` with secrets taken out: the given values, then the shapes above."""
    out = str(text)
    for secret in secrets:
        if secret and len(secret) >= 6:
            out = out.replace(secret, "***")
    out = _GOOGLE_KEY.sub("***", out)
    return _KEY_IN_TEXT.sub(r"\1\2***", out)


def _retry_delay(error: urllib.error.HTTPError, attempt: int) -> float:
    """Seconds to wait before the next attempt.

    The provider's own `Retry-After` wins when it sends a short one, because it
    knows when it will be ready; otherwise the backoff grows with the attempt.
    """
    try:
        header = str((error.headers or {}).get("Retry-After", "") or "").strip()
    except Exception:  # pragma: no cover - a provider with no usable headers
        header = ""
    if header.isdigit():
        return min(float(header), MAX_RETRY_AFTER)
    return BACKOFF_SECONDS * attempt


def _post_json(
    url: str,
    payload: dict,
    headers: dict,
    timeout: float,
    *,
    opener: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    attempts: int = MAX_ATTEMPTS,
) -> dict:
    """POST JSON and return the decoded body, retrying 429 and 5xx a couple of times."""
    open_url = opener or urllib.request.urlopen
    attempts = max(1, int(attempts))
    body = json.dumps(payload).encode("utf-8")
    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        try:
            with open_url(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = ""
            try:
                detail = error.read().decode("utf-8", "replace")[:300]
            except Exception:  # pragma: no cover - the body is a nicety, not the error
                detail = ""
            if error.code not in RETRY_STATUSES or attempt >= attempts:
                raise RuntimeError(redact(f"{url} returned HTTP {error.code}: {detail}")) from error
            sleep(_retry_delay(error, attempt))
        except urllib.error.URLError as error:
            raise RuntimeError(redact(f"could not reach {url}: {error.reason}")) from error
    raise RuntimeError(f"{url} failed after {attempts} attempts")  # pragma: no cover


def _missing(name: str, what: str) -> RuntimeError:
    return RuntimeError(f"{name} is not set, so {what} cannot be called. Export it in the environment.")


def _fallback_models_from_env() -> tuple[str, ...]:
    """The fallback list: the default one, or GEMINI_FALLBACK_MODELS when set."""
    raw = os.environ.get("GEMINI_FALLBACK_MODELS")
    if raw is None or not raw.strip():
        return _GEMINI_FALLBACK_DEFAULT
    if raw.strip().lower() in ("none", "off", "-"):
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _gemini_text(data: dict) -> str:
    """The answer inside a generateContent response."""
    try:
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(part.get("text", "") for part in parts).strip()
    except (KeyError, IndexError, TypeError) as error:
        raise RuntimeError(f"unexpected generateContent response: {data!r}") from error


def _model_from_env(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value and value.strip():
            return value.strip()
    return None


# ---------------------------------------------------------------------------
# OpenAI-compatible
# ---------------------------------------------------------------------------


class OpenAICompatibleLLM:
    """`/chat/completions` and `/embeddings` on any OpenAI-compatible server."""

    name = "openai"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        embed_model: str | None = None,
        base_url: str | None = None,
        timeout: float = 60.0,
        transport: Transport | None = None,
    ) -> None:
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY") or ""
        self.model = model or _model_from_env("OPENAI_MODEL", "ASKBOARD_OPENAI_MODEL") or ""
        self.embed_model = (
            embed_model
            or _model_from_env("OPENAI_EMBED_MODEL", "ASKBOARD_OPENAI_EMBED_MODEL")
            or _OPENAI_EMBED_DEFAULT
        )
        self.base_url = (
            base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        ).rstrip("/")
        self.timeout = timeout
        self._transport: Transport = transport or _post_json

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        self._require_key()
        if not self.model:
            raise _missing("OPENAI_MODEL", "complete()")
        payload = {
            "model": self.model,
            "max_tokens": int(max_tokens),
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        data = self._transport(
            f"{self.base_url}/chat/completions", payload, self._headers(), self.timeout
        )
        try:
            return data["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError) as error:
            raise RuntimeError(f"unexpected chat response from {self.base_url}: {data!r}") from error

    def embed(self, texts: list[str]) -> list[list[float]]:
        texts = list(texts)
        if not texts:
            return []
        self._require_key()
        payload = {"model": self.embed_model, "input": texts}
        data = self._transport(
            f"{self.base_url}/embeddings", payload, self._headers(), self.timeout
        )
        try:
            return [item["embedding"] for item in data["data"]]
        except (KeyError, TypeError) as error:
            raise RuntimeError(f"unexpected embeddings response from {self.base_url}: {data!r}") from error

    # -- internals ---------------------------------------------------------

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _require_key(self) -> None:
        if not self.api_key:
            raise _missing("OPENAI_API_KEY", "the OpenAI-compatible provider")


# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------


class GeminiLLM:
    """`generateContent` and `embedContent` on the Gemini API."""

    name = "gemini"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        embed_model: str | None = None,
        base_url: str | None = None,
        timeout: float = 60.0,
        attempt_timeout: float = GEMINI_ATTEMPT_TIMEOUT,
        total_budget: float = GEMINI_TOTAL_BUDGET,
        fallbacks: Sequence[str] | None = None,
        transport: Transport | None = None,
    ) -> None:
        self.api_key = (
            api_key
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
            or ""
        )
        self.model = model or _model_from_env("GEMINI_MODEL", "ASKBOARD_GEMINI_MODEL") or ""
        self.embed_model = (
            embed_model
            or _model_from_env("GEMINI_EMBED_MODEL", "ASKBOARD_GEMINI_EMBED_MODEL")
            or _GEMINI_EMBED_DEFAULT
        )
        self.base_url = (
            base_url
            or os.environ.get("GEMINI_BASE_URL")
            or "https://generativelanguage.googleapis.com/v1beta"
        ).rstrip("/")
        self.timeout = timeout
        # complete() walks a chain (see the constants at the top of this module).
        self.attempt_timeout = attempt_timeout
        self.total_budget = total_budget
        self.fallbacks = (
            tuple(fallbacks) if fallbacks is not None else _fallback_models_from_env()
        )
        self._transport: Transport = transport or _post_json

    def model_chain(self) -> list[str]:
        """The models complete() tries, in order: the primary, then the fallbacks.

        An id that appears twice is tried once, and an empty id is dropped, so
        the chain is exactly the distinct model names to ask.
        """
        chain: list[str] = []
        for name in (self.model, *self.fallbacks):
            name = (name or "").strip()
            if name and name not in chain:
                chain.append(name)
        return chain

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        self._require_key()
        if not self.model:
            raise _missing("GEMINI_MODEL", "complete()")
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"maxOutputTokens": int(max_tokens)},
        }
        deadline = time.monotonic() + float(self.total_budget)
        failures: list[str] = []
        for model in self.model_chain():
            # A short timeout per model, and never more than the budget left, so
            # the next model starts while the user is still waiting.
            timeout = min(float(self.attempt_timeout), deadline - time.monotonic())
            if timeout <= 0:
                failures.append(f"{model}: no time left in the budget")
                break
            try:
                return _gemini_text(self._generate(model, payload, timeout))
            except Exception as error:  # noqa: BLE001 - any failure means: the next model
                # A 429, a 5xx, a timeout, a retired model id or a malformed
                # answer: asking the next model beats waiting on this one again.
                failures.append(redact(f"{model}: {error}", self.api_key))
        _LOG.warning("every Gemini model failed: %s", " | ".join(failures))
        raise ModelUnavailable(MODEL_UNAVAILABLE_AR) from None

    def _generate(self, model: str, payload: dict, timeout: float) -> dict:
        """One generateContent call, one attempt: the chain does the retrying.

        The default transport retries 429 and 5xx on its own, which would spend
        the whole budget on the model that is busy. So a default Gemini call
        asks it for a single attempt; a transport a test passes in is called
        as it is.
        """
        url = f"{self.base_url}/models/{model}:generateContent"
        if self._transport is _post_json:
            return _post_json(url, payload, self._headers(), timeout, attempts=1)
        return self._transport(url, payload, self._headers(), timeout)

    def embed(self, texts: list[str]) -> list[list[float]]:
        texts = list(texts)
        if not texts:
            return []
        self._require_key()
        payload = {
            "requests": [
                {
                    "model": f"models/{self.embed_model}",
                    "content": {"parts": [{"text": text}]},
                }
                for text in texts
            ]
        }
        data = self._transport(
            f"{self.base_url}/models/{self.embed_model}:batchEmbedContents",
            payload,
            self._headers(),
            self.timeout,
        )
        try:
            return [item["values"] for item in data["embeddings"]]
        except (KeyError, TypeError) as error:
            raise RuntimeError(f"unexpected embeddings response: {data!r}") from error

    # -- internals ---------------------------------------------------------

    def _headers(self) -> dict:
        # The key travels in a header, not the URL, so it cannot end up in a
        # logged URL or in the error messages _post_json builds from one.
        return {"x-goog-api-key": self.api_key}

    def _require_key(self) -> None:
        if not self.api_key:
            raise _missing("GEMINI_API_KEY", "the Gemini provider")


# ---------------------------------------------------------------------------
# Choosing one
# ---------------------------------------------------------------------------


def get_llm(name: str | None = None, **kwargs: Any) -> Any:
    """Build the model the environment asks for, the offline mock by default.

    ASKBOARD_LLM=mock (default) | openai | gemini
    """
    choice = (name or os.environ.get("ASKBOARD_LLM") or "mock").strip().lower()
    if choice in ("mock", "offline", "test", ""):
        return MockLLM(**kwargs)
    if choice in ("openai", "openai-compatible", "compatible"):
        return OpenAICompatibleLLM(**kwargs)
    if choice in ("gemini", "google"):
        return GeminiLLM(**kwargs)
    raise ValueError(f"unknown model provider {choice!r}: use mock, openai or gemini")
