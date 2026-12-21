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
    "OpenAICompatibleLLM",
    "Transport",
    "get_llm",
]

# A transport takes (url, payload, headers, timeout) and returns the decoded
# JSON body. Tests pass a fake one, which is how the providers are checked
# without a network.
Transport = Callable[[str, dict, dict, float], dict]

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
                raise RuntimeError(f"{url} returned HTTP {error.code}: {detail}") from error
            sleep(_retry_delay(error, attempt))
        except urllib.error.URLError as error:
            raise RuntimeError(f"could not reach {url}: {error.reason}") from error
    raise RuntimeError(f"{url} failed after {attempts} attempts")  # pragma: no cover


def _missing(name: str, what: str) -> RuntimeError:
    return RuntimeError(f"{name} is not set, so {what} cannot be called. Export it in the environment.")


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
        self._transport: Transport = transport or _post_json

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        self._require_key()
        if not self.model:
            raise _missing("GEMINI_MODEL", "complete()")
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"maxOutputTokens": int(max_tokens)},
        }
        data = self._transport(
            f"{self.base_url}/models/{self.model}:generateContent",
            payload,
            self._headers(),
            self.timeout,
        )
        try:
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(part.get("text", "") for part in parts).strip()
        except (KeyError, IndexError, TypeError) as error:
            raise RuntimeError(f"unexpected generateContent response: {data!r}") from error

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
