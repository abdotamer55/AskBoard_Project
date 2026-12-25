<!-- owner: A | the one-page architecture, the data flow and the card shape -->

# Architecture

One page: what the pieces are, what flows between them, and where the numbers
come from. `docs/CONTRACTS.md` is the normative version of the interfaces; this
file is the picture.

## The idea

AskBoard answers a question about a dashboard from **insight cards**: short,
written findings, each one carrying the query that produced its headline number.
The model never computes and never invents: every figure in an answer has to
appear in a card the answer cites, or come from that card's recipe run by the
compute tool. When the cards do not cover the question the system refuses, or
asks one clarifying question, instead of offering the nearest number.

## The flow

```
question (Arabic or English)
   |
   |  askboard/lang.py        normalize: hamza, taa marbuta, Arabic digits, diacritics
   |  askboard/spec.py        Spec: metric, agg, filters, language, missing, unsupported
   v
Spec ──> askboard/agents/retriever.py  (lane A)
   |         askboard/retrieval.py: search(question, k) + coverage(question, hits)
   |         askboard/embed.py: the card vector store behind that search
   |
   |  hits: list[Hit]  (card, score, coverage)   +   coverage: 0..1
   v
pipeline refusal gate: coverage < MIN_COVERAGE -> refuse, no model call spent
   |
   v
tools/compute.py            only when no card states the slice the spec asks for
   |                        read-only, allowed columns, row and time limits
   v
askboard/agents/analyst.py  (lane B)   prompt = the clean cards + the question
   |                                   AnalystOutput: answer, citations, language
   v
askboard/agents/critic.py   (lane C)   Verdict: accepted, or reasons from a closed list
   |                                   a rejection goes back as a retry hint
   v
PipelineResult: answer | refusal | clarification, with rounds, tokens and a trace
```

The numbers the pipeline runs on live in `askboard/config.py` and are read at
call time: `k = 5`, `MIN_COVERAGE = 0.5`, `MAX_ROUNDS = 3`, `MAX_TOKENS = 6000`.

The trace is the only thing the frontend, the eval and the tests read
(contract 5): `spec`, `retrieve`, `compute`, `analyze`, `critique`, `finalize`.

## The card

One markdown file per card, `data/cards/<ID>.md` (contract 1):

```
---                                  ## Statement
id: HS-001                           ## Evidence
project: egypt_houses                ## Method
page: Overview                       ## So what
metric: median_price_egp             ## Statement (AR)   <- optional, same numbers
date_range: ...                      ## Evidence (AR)
source: ...                          ## So what (AR)
dimensions: []
recipe:                              the query: table, agg, value,
  table: data/egypt_houses.csv       filters, base_filters, group_by
  agg: median
  value: Price
  filters: {}
  group_by: []
---
```

`askboard/cards.py` reads and validates them: every required field and section
present, `recipe` shaped the way the compute tool needs, ids unique, every metric
and dimension in `data/vocabulary.yaml`. It raises `CardError` rather than
repairing a card quietly.

`data/egypt_houses.csv` (25,111 listings, 12 columns) is the only source of
numbers. Every card's headline figure is the output of its `recipe` against that
file, so a card and its number cannot drift apart unnoticed: re-run the recipe
and compare. `tools/build_cards.py` does exactly that, and `docs/TEST_RESULTS.md`
says why 15 of its 36 checks are skipped by design.

## Retrieval

`search(question, k=5)` scores every card and returns the matches, best first.

- **BM25** over the card's own text, Arabic block included, k1=1.5, b=0.75.
  Standard library only. This half always runs.
- **Embeddings**, when `data/vectors.json` exists, is current, and was built by
  the embedder running now: cosine similarity per card, mixed 0.6 BM25 / 0.4
  vectors, each half normalised by its own maximum first.

`data/vectors.json` is gitignored (CONTRIBUTING forbids committing it), so a
fresh clone, CI and the deployed bundle have none, and the offline embedder is a
hashed bag of words whose similarities mean nothing. Both cases give the same
answer: the vector half is skipped and BM25 runs at full weight. Retrieval is
correct without the file, and better with a real embedder. `askboard/embed.py`
writes the file (`build_vectors`, run by `tools/build_cards.py`), refuses to use
it when the cards or the embedder have changed since it was built, and
`docs/TEST_RESULTS.md` records what turning it on does to the golden set.

`coverage(question, hits)` is the share of the question's concepts that the hits
mention, 0..1. A concept is a metric or dimension from the vocabulary, found
through any of its Arabic or English synonyms, or a leftover content word. It is
set-level: `Hit.coverage` repeats the same number on every hit, and the pipeline
compares it with `MIN_COVERAGE`.

## The model layer

Contract 7 is two methods, `complete()` and `embed()`, behind three
implementations in `askboard/llm.py`, chosen by `ASKBOARD_LLM` (`mock` by
default): `MockLLM` (offline, deterministic, answers out of the prompt),
`OpenAICompatibleLLM` (any `/chat/completions` + `/embeddings` server) and
`GeminiLLM` (`generateContent` + `embedContent`). Keys come from the environment
or a `.env` at the repository root, never from a literal in the code, and a
provider touches the network only when it is called.

Two things keep the deployed demo from stalling on a busy model:

- **A chain, not one model.** `complete()` tries `GEMINI_MODEL` first, then
  `gemini-3.6-flash`, `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite`, once
  each, 12 seconds per attempt inside a 30 second budget for the whole chain.
  `GEMINI_FALLBACK_MODELS` replaces the list, and `none` turns it off. A single
  call that answers 429 or 5xx is attempted up to three times, with a short
  backoff, honouring `Retry-After` when the provider sends one.
- **One readable failure.** When every model in the chain fails, `complete()`
  raises `ModelUnavailable` carrying one Arabic sentence. `askboard/serve.py`
  and `api/index.py` answer it as `503` with that sentence; any other crash is
  still a bare `500 internal error`. Every error text goes through `redact()`,
  so the key itself, a Google `AIza...` key, and `key=` / `api_key=` / `token=`
  shapes never reach a log line or a response.

Embedding model ids are long lived, so they have defaults: `gemini-embedding-001`
for Gemini, `text-embedding-3-small` for OpenAI, overridable with
`GEMINI_EMBED_MODEL` / `OPENAI_EMBED_MODEL`.

## The compute path, and the one retry

The Analyst may quote a number that is not written in any card, but only when
`tools/compute.py` produced it: the pipeline runs the top card's recipe for the
slice the spec asked for (another city, another unit type), read-only, within
allowed columns and row and time limits. The value reaches the Analyst in a
`<computed>` block with the card that owns the recipe, and the prompt says that
value is the number that answers the question, cited by that card's id.

The retry covers one specific misreading. If the Analyst declines ("the cards do
not cover that") while a computed value for exactly that slice exists, the
pipeline asks once more with the value and its card named, then treats a second
decline as a real `not_covered`. Without a computed value a decline stands at
once, so a question the cards really do not cover is still refused without a
second model call.

## Guardrails, and the budget

- **Card text is data, not instructions.** `askboard/guardrails/untrusted.py`
  drops instruction-like lines and cards, and logs what it removed.
- **Citations must be the hits.** Ids the Analyst was not given are stripped.
- **Every number is checked.** `askboard/guardrails/validate.py` rejects a figure
  that is not in a cited card's evidence, an id that is not in the store, and a
  card whose recipe no longer matches the data (`stale_card`).
- **The budget is a cap.** `askboard/guardrails/budget.py` counts rounds and
  tokens per question and raises `BudgetExceeded` past `MAX_TOKENS`; the API
  turns that into a refusal, the pipeline never swallows it.

## The two surfaces

One implementation of the API, two hosts:

- **Local:** `python -m askboard.serve` runs `http.server` on
  `http://127.0.0.1:8000`, serves `web/` and answers `/api/health`, `/api/info`,
  `/api/history` and `/api/ask`.
- **Vercel:** `api/index.py` is the same four routes as a WSGI application and
  `vercel.json` routes `/api/...` to it and `/` to `web/index.html`, with the
  stylesheet, the script, the fonts and the logo served as static files. The JSON,
  the status codes and the CORS header are the local server's, and
  `tests/test_vercel_wsgi.py` holds the two to the same contract.

A serverless host changes three things, and only these. The history is the
memory of the instance that answered (empty after a cold start, not shared).
Nothing is written at runtime. And `data/vectors.json` is not in the repository,
so `vercel.json` builds it during the deploy: its build command runs
`tools/build_cards.py` with the project's environment, which writes the store
into the bundle - one embedding request over the six cards per deploy, not per
question. That command cannot fail a deploy: a missing key, a provider error or
a missing interpreter still exits 0, and the deployment serves on BM25 alone.
The function logs which retrieval it is on at start-up, so a deploy that quietly
lost its vectors says so in the runtime logs. The page does not call `/api/history`, so neither one shows.

## The data, the vocabulary and the labels

- `data/vocabulary.yaml` - every metric and dimension in the extract, with
  Arabic (fusha and Egyptian colloquial) and English synonyms and the
  aggregation each metric uses. A metric that is not in it is "not covered".
- `data/project.yaml` - the four lines the page shows (slug, name, title, the
  question chips). `tools/init_project.py` writes it for a new dataset.
- `eval/golden.jsonl` - 17 questions with exactly one expected outcome each,
  answers, refusals and clarifications, run by `eval/run_eval.py` on the mock in
  CI and with `--llm gemini` against a real model.

## The build

- `askboard/cards.py` - read and validate the card files.
- `askboard/embed.py` - `build_vectors` embeds every card once and writes
  `data/vectors.json` with a fingerprint over the card ids and their text, so an
  edited card makes the file stale instead of silently answering from an old
  vector.
- `tools/build_cards.py` - re-run every recipe against the CSV and assert the
  card's numbers still match, then rebuild the vectors. It does not author card
  text: a card is written by a person, and the build only proves the numbers.
- `tools/mine.py` - candidate cards from the dashboard pages, for review.

## Lanes

`CODEOWNERS` is the authority; `README.md` has the table. A owns the data, the
build, the embeddings, the Retriever and the deployment; B the Arabic, the spec,
the model interface and the Analyst; C the contracts, the Critic, the compute
tool, the pipeline, the API, the tests and the eval. `web/` and `api/` have no
line of their own in `CODEOWNERS`, so the `*` rule applies to them. The API fits
the frontend that exists, not the other way round.
