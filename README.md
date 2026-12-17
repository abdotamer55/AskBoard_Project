<p align="center">
  <img src="assets/askboard-banner.png" alt="AskBoard — Ask your data. Trust every number." width="100%">
</p>

<div dir="rtl">.

</div>

# AskBoard

AskBoard answers questions about a fixed set of insight cards. It never invents a number: every figure in an answer has to appear in a card that the answer cites, and when the cards do not cover the question the system refuses or asks one clarifying question instead of guessing.

The project is built by three people in parallel lanes. The contracts in `docs/CONTRACTS.md` are what the lanes talk to each other through, and `CODEOWNERS` decides who edits which file.

## What it does

- Takes a question in Arabic or English, normalizes it, and extracts a spec (metric, aggregation, filters).
- Retrieves the cards that match, using BM25 plus embeddings, and reports a coverage score.
- Writes an answer with citations, using only the retrieved cards.
- Verifies the answer before it leaves: every number must be in a cited card, every citation must resolve, and the answer must answer the question.
- Returns one of three things: an answer, a refusal with a reason, or one clarification question. Every run leaves a trace.

## Architecture in one paragraph

A question enters at the HTTP API, gets normalized and turned into a `Spec`, and goes to the Retriever, which searches the card store and returns ranked `Hit`s with a coverage score. If coverage is too low the pipeline refuses before spending a model call. Otherwise the Analyst writes an answer with citations from those hits only, the Critic checks it against the cards, and the pipeline either accepts it or retries up to three rounds inside a token budget. The whole thing is Python 3.10+ with the standard library only: the model sits behind one interface, so tests and CI run offline on a mock, and the only external pieces are the insight cards themselves and an optional API key.

## Who owns what

| Lane | Owner | Folders and files | What that lane delivers |
| --- | --- | --- | --- |
| A | Abdelrhman Tamer (repo owner) | `askboard/cards.py`, `askboard/embed.py`, `askboard/retrieval.py`, `askboard/agents/retriever.py`, `tools/build_cards.py`, `tools/mine.py`, `data/`, `fixtures/` | The data: Excel, insights, KPIs, the vocabulary, the card build, the embeddings and `vectors.json`, and the Retriever |
| B | Ibrahim Mohamed | `askboard/lang.py`, `askboard/spec.py`, `askboard/llm.py`, `askboard/agents/analyst.py`, `askboard/guardrails/untrusted.py`, `prompts/` | Arabic normalization, spec extraction, the model interface, the Analyst and its prompts |
| C | Mohamed Waleed Adly | `askboard/models.py`, `askboard/config.py`, `askboard/trace.py`, `askboard/pipeline.py`, `askboard/serve.py`, `askboard/agents/critic.py`, `askboard/guardrails/validate.py`, `askboard/guardrails/budget.py`, `tools/compute.py`, `eval/`, `tests/`, `web/` | The contracts, the Critic and the checks, the compute tool, the pipeline, the API, the tests and the golden set, the demo |

`web/` is the existing frontend. It is not owned by any lane and must not be modified: the API returns the result in the shape the frontend already expects.

## Data and cards

`data/` is the only source of numbers. Nothing in an answer may come from anywhere else.

- `data/egypt_houses.csv` - the extract the cards are built on: 25,111 property listings, 12 columns, taken from `abdotamer55/Egypt-Houses-Price` (`data/Egypt_Houses_Cleaned.csv`). No personal data, only listing attributes, so it is committed and every recipe can be re-run.
- `data/cards/HS-001.md` to `HS-006.md` - the six insight cards, one file each, for project `egypt_houses`. The set came from the Tally repo's card work; the questions are the same and the numbers are recomputed from the extract, because Tally's cards were built on invented demo data. `data/cards/README.md` has the mapping and the format.
- `data/vocabulary.yaml` - every metric and dimension in the extract, with Arabic (fusha and Egyptian colloquial) and English synonyms, and the aggregation each metric uses (contract 11).
- `fixtures/cards_fixture.md` - three of those cards verbatim, in one file, so lanes B and C can build before the rest lands.
- `fixtures/sales_fixture.csv` - 25 real rows from the extract, five each from the five biggest cities, so the compute tool has something to group.

Every card carries a `recipe`: the table, aggregation, value column or expression, filters and
group-by that produce its headline number. The recipe is the contract between a card and the data.
If a recipe and a number disagree, the card is wrong.

## How to run

```bash
git clone https://github.com/abdotamer55/AskBoard_Project.git
cd AskBoard_Project
python -m unittest discover -s tests -v
```

Later, once the stubs are in, the API runs with:

```bash
python -m askboard.serve
```

No dependencies to install: Python 3.10 or newer, standard library only. Any model key goes in `.env` (never committed).

## Status

This is the M0 skeleton. The folder tree, the contracts, the CI workflow and the ownership rules are in place, and every module file exists but is empty except for one header line naming its owner. Nothing is implemented yet, so the tests discover zero cases and CI stays green. Each lane fills its own files and adds its own test cases.

## Docs

- `docs/CONTRACTS.md` - the 12 shared contracts (8 original plus 4 new) and the frontend API contract.
- `CONTRIBUTING.md` - branches, pull requests, and how a contract changes.
- `CODEOWNERS` - path to owner, enforced by GitHub review requests.

