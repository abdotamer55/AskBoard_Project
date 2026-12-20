# Contracts

These are not suggestions. They are the only thing the lanes talk to each other through. A change is a pull request touching `askboard/models.py` and this file together, with all three approvals. Contracts 1 to 8 are the original set, 9 to 12 came with the spec, compute, vocabulary and golden set work.

## 1. Card

The id is unique, and every number that appears in an answer has to appear in the `evidence` of a cited card. A KPI card has the same shape with `dimensions` empty.

```python
@dataclass(frozen=True)
class Card:
    id: str; project: str; page: str; metric: str
    date_range: str; source: str
    statement: str; evidence: str; method: str; so_what: str
    recipe: dict            # the query: table, columns, filter
    dimensions: list[str]   # empty on KPI cards
    body_ar: str | None = None
```

## 2. Retrieval

Never raises on an empty question or an empty card store. Returns an empty list when nothing matches, sorted by descending score.

```python
def search(question: str, k: int = 5) -> list[Hit]
def coverage(question: str, hits: list[Hit]) -> float   # 0..1

@dataclass
class Hit: card: Card; score: float; coverage: float
```

## 3. Analyst

Citations must be a subset of the hits it was given. If it calls the compute tool, it returns the number the tool returned, unchanged.

```python
def run(question: str, hits: list[Hit], computed: ComputeResult | None) -> AnalystOutput

@dataclass
class AnalystOutput:
    answer: str; citations: list[str]; language: str
    computed: ComputeResult | None
```

## 4. Critic

Reasons come from a closed list. A new reason is a contract change.

```python
# allowed rejection reasons
no_citation, unknown_card, number_not_in_card,
stale_card, missing_so_what, off_question, empty_answer

def run(question: str, output: AnalystOutput, hits: list[Hit]) -> Verdict

@dataclass
class Verdict: accepted: bool; reasons: list[str]; retry_hint: str
```

## 5. Trace

Step names are fixed. The frontend, the eval and the tests read from here only.

```python
# allowed step names
spec, retrieve, compute, analyze, critique, finalize

{"step": "spec", "round": 0, "ok": true,
 "note": "metric=sales agg=max filters={year:2020}"}
```

## 6. PipelineResult

The JSON keeps the same snake_case names, so the frontend does no mapping. A clarification reply travels in the same `answer` field with `needs_clarification` set.

```python
@dataclass
class PipelineResult:
    answer: str; citations: list[str]
    refused: bool; refusal_reason: str | None
    needs_clarification: bool
    rounds: int; tokens_used: int; trace: list[dict]
```

## 7. Model interface

One signature for all providers, plus one for embeddings. The key comes from the environment only, and the mocks must work offline so CI runs without a network.

```python
class LLM(Protocol):
    def complete(self, system: str, user: str, max_tokens: int = 800) -> str: ...
    def embed(self, texts: list[str]) -> list[list[float]]: ...
```

## 8. Budget

Both numbers live in `config.py` and are enforced in `budget.py`. The pipeline may not exceed the cap and may not swallow the exception.

```python
MAX_ROUNDS = 3
MAX_TOKENS = 6000

class BudgetExceeded(Exception): ...

budget.charge(tokens)   # raises when the cap is passed
```

## 9. Spec (new)

The extractor's output. Empty `missing` means carry on, non-empty means ask one question. A non-empty `unsupported` means the metric is not covered.

```python
@dataclass
class Spec:
    metric: str | None; agg: str | None
    filters: dict[str, str]; language: str
    missing: list[str]          # required slots that are absent
    unsupported: str | None     # metric that is not in the vocabulary
    raw: str
```

## 10. Compute tool (new)

Read only, allowed columns only, a row and time limit, and it never raises: a failure comes back as `ok=False` with an `error`.

```python
def compute(recipe: dict, params: dict) -> ComputeResult

@dataclass
class ComputeResult:
    value: float | None; query: str; rows: int
    ok: bool; error: str | None
    source: str | None = None   # the card whose recipe produced the number
```

## 11. Vocabulary (new)

Every metric in the Excel has an entry. A metric that is missing is "not covered", never the nearest guess.

```yaml
metrics:
  sales:   {ar: [المبيعات, البيع, الإيرادات], en: [sales, revenue], agg: sum}
dimensions:
  year:    {ar: [السنة, العام], en: [year]}
  country: {ar: [الدولة, البلد], en: [country]}
```

## 12. Golden set case (new)

Every case has exactly one expected outcome: an answer, a refusal, or a clarification. CI runs all of them and reports the numbers.

```jsonl
{"q": "أعلى مبيعات في ٢٠٢٠", "expect": "answer", "citations": ["HS-001"], "value": 12345}
{"q": "مين أحسن لاعب؟", "expect": "refuse"}
```

## Frontend contract (outside the 12, written in M0)

The frontend is not modified for this project, so the API has to fit it.

```
POST /api/ask     {"question": "...", "project": "askboard"}  ->  PipelineResult
GET  /api/health
GET  /api/history?limit=20
```

A clarification comes back as plain text in `answer` with `needs_clarification: true`, so the frontend needs no change. Any error comes back as `{"error": "..."}` with a 400 or 500 status.

## Note on file ownership inside the model interface

Contract 7 covers both `complete()` and `embed()`, but they are filled by different lanes: `askboard/llm.py` (lane B) implements `complete()` and the providers, and `askboard/embed.py` (lane A) implements `embed()` and the vectors build. The protocol itself lives in `askboard/models.py` (lane C).
