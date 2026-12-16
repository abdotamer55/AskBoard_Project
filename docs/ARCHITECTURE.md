<!-- owner: A | the one-page architecture, the data flow and the card shape -->

# Architecture

One page: what the pieces are, what flows between them, and where the numbers
come from. The contracts themselves are in `docs/CONTRACTS.md`; this file is the
picture they describe.

## The idea

AskBoard answers a question about a dashboard from **insight cards**: short,
written findings, each one carrying the query that produced its headline number.
The model never computes and never invents: every figure in an answer has to
appear in a card the answer cites. When the cards do not cover the question the
system refuses, or asks one clarifying question, instead of offering the nearest
number.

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
askboard/agents/analyst.py  (lane B)   prompt = the cards + the question
   |                                   AnalystOutput: answer, citations, language
   v
askboard/agents/critic.py   (lane C)   Verdict: accepted, or reasons from a closed list
   |
   v
PipelineResult: answer | refusal | clarification, with rounds, tokens and a trace
```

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
and compare.

## Retrieval

`search(question, k=5)` scores every card and returns the matches, best first.

- **BM25** over the card's own text, Arabic block included, k1=1.5, b=0.75.
  Standard library only. This half always runs.
- **Embeddings**, when `data/vectors.json` exists, is current, and was built by
  the embedder running now: cosine similarity per card, mixed 0.6 BM25 / 0.4
  vectors, each half normalised by its own maximum first.

`data/vectors.json` is gitignored, so a fresh clone and CI have none, and the
offline embedder is a hashed bag of words whose similarities mean nothing. Both
cases give the same answer: the vector half is skipped and BM25 runs at full
weight. Retrieval is correct without the file, and better with a real embedder.

`coverage(question, hits)` is the share of the question's concepts that the hits
mention, 0..1. A concept is a metric or dimension from the vocabulary, found
through any of its Arabic or English synonyms, or a leftover content word. It is
set-level: `Hit.coverage` repeats the same number on every hit, and the pipeline
compares it with `MIN_COVERAGE`.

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
build, the embeddings and the Retriever; B the Arabic, the spec, the model
interface and the Analyst; C the contracts, the Critic, the compute tool, the
pipeline, the API, the tests and the eval. Nothing in `web/` changes: the API
fits the existing frontend, not the other way round.

## What is still missing

- `askboard/config.py`, `askboard/pipeline.py`, `askboard/serve.py`,
  `askboard/agents/critic.py`, `askboard/guardrails/validate.py`,
  `askboard/guardrails/budget.py`, `tools/compute.py` and `eval/` (lane C).
- `tools/build_cards.py` and `tools/mine.py` (lane A).
