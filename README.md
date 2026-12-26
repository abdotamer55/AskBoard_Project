<p align="center">
  <img src="assets/askboard-banner.png" alt="AskBoard — Ask your data. Trust every number." width="100%">
</p>

<p align="center">
  <a href="https://ask-board-project.vercel.app/"><b>Live demo: ask-board-project.vercel.app</b></a>
</p>

# AskBoard

AskBoard answers questions about a fixed set of insight cards. It never invents a number: every figure in an answer has to appear in a card that the answer cites, and when the cards do not cover the question the system refuses or asks one clarifying question instead of guessing.

The three lanes are merged. The pipeline, the Critic, the compute tool, the API and the golden-set eval are in `main`, the suite runs offline on the mock in about a second, and the only thing that changes between a test run and a real answer is which `LLM` sits behind the interface.

The project is built by three people in parallel lanes. The contracts in `docs/CONTRACTS.md` are what the lanes talk to each other through, and `CODEOWNERS` decides who edits which file.

## What it answers, and what it refuses

Every run returns exactly one of three things, and the JSON says which one without you parsing the text:

| Outcome | When it happens | What comes back |
| --- | --- | --- |
| An answer | The cards cover the question | the answer with `[HS-002]` citations, `refused: false`, `needs_clarification: false` |
| A refusal | Coverage is below `MIN_COVERAGE`, the metric is not in the vocabulary, or no card carries the number | `refused: true` and a `refusal_reason` from the closed list |
| One question | The question is about this data but a required slot is missing | the question itself in `answer`, with `needs_clarification: true` |

On the current card set:

- `What is the median asking price across the market?` gets an answer from HS-001, coverage 1.00.
- `إيه وسيط سعر المتر للشقق؟` gets an answer from HS-006, coverage 1.00.
- `إيه الوضع في السوق؟` gets one question back: the metric and the city are both missing.
- `Who is the best player?` is refused. The metric is not in the vocabulary, and no card is offered as a near miss.
- `What is the rental yield in Cairo?` is refused. `rental` is not covered by any metric in `data/vocabulary.yaml`.

## How it works

```
question (Arabic or English)
   |
   |  askboard/lang.py          normalize: hamza, taa marbuta, Arabic digits, diacritics
   |  askboard/spec.py          Spec: metric, agg, filters, language, missing, unsupported
   v
Spec ──> askboard/agents/retriever.py
   |         askboard/retrieval.py: search(question, k) + coverage(question, hits)
   |         askboard/embed.py: the card vector store behind that search
   |
   |  hits: list[Hit] (card, score, coverage) + coverage: 0..1
   v
pipeline refusal gate: coverage < MIN_COVERAGE -> refuse, no model call spent
   |
   v
tools/compute.py            only when a card does not state the slice the spec asks for
   |
   v
askboard/agents/analyst.py  prompt = the clean cards + the question
   |                        AnalystOutput: answer, citations, language
   v
askboard/agents/critic.py   Verdict: accepted, or reasons from the closed list
   |
   v
PipelineResult: answer | refusal | clarification, with rounds, tokens and a trace
```

- **The spec is deterministic.** `spec.py` reads the question with rules, not a model, so the same question gives the same `Spec` every time: metric, aggregation, filters, language, and the slots that are missing.
- **Retrieval is hybrid.** BM25 over the card text always runs. When `data/vectors.json` exists, is current and was built by the embedder running now, cosine similarity is mixed in at 0.6 BM25 and 0.4 vectors, each half normalised by its own maximum. Without a usable store the vector half is skipped and BM25 runs at full weight, so a fresh clone and CI get the same correct behaviour with no setup.
- **The gate is free.** A question the cards do not cover is refused before a single token is spent.
- **The model never computes.** When the number is not in a card, `tools/compute.py` runs the recipe read-only over allowed columns, with a row and a time limit, and the Analyst quotes the value unchanged. A failed query comes back as `ok=False`, not as an exception.
- **The Critic has the last word.** It accepts or rejects against a closed list of reasons: `no_citation`, `unknown_card`, `number_not_in_card`, `stale_card`, `missing_so_what`, `off_question`, `empty_answer`. A rejection goes back to the Analyst as a `retry_hint`, at most `MAX_ROUNDS` rounds inside a `MAX_TOKENS` budget, and `BudgetExceeded` is raised, never swallowed.
- **The trace is the interface.** Every run records the steps `spec`, `retrieve`, `compute`, `analyze`, `critique`, `finalize`. The frontend, the eval and the tests read from the trace only.

## The cards, and where the numbers come from

`data/` is the only source of numbers. Nothing in an answer may come from anywhere else.

- `data/egypt_houses.csv` - the extract the cards are built on: 25,111 property listings, 12 columns, taken from `abdotamer55/Egypt-Houses-Price` (`data/Egypt_Houses_Cleaned.csv`). No personal data, only listing attributes, so it is committed and every recipe can be re-run.
- `data/cards/HS-001.md` to `HS-006.md` - the six insight cards, one file each, for project `egypt_houses`.

| Card | Question it answers |
| --- | --- |
| HS-001 | median asking price across the market |
| HS-002 | which city has the highest price per m2 |
| HS-003 | how far a big city sits below the top one |
| HS-004 | the unit type mix |
| HS-005 | cash against installment asking price |
| HS-006 | price per m2 by unit type |

A card is a markdown file: YAML frontmatter, then `## Statement`, `## Evidence`, `## Method` and `## So what`, plus an optional Arabic block that repeats the same digits character for character so an Arabic answer can be checked against the card.

Every card carries a `recipe`: the table, aggregation, value column or expression, filters and group-by that produce its headline number. The recipe is the contract between a card and the data. If a recipe and a number disagree, the card is wrong.

That is checkable, so it is checked:

```bash
python tools/build_cards.py           # re-run every recipe, assert the figures, rebuild the vectors
python tools/build_cards.py --check   # the same check, write nothing
```

The build re-runs each recipe against the CSV, formats the result the way the card does, and asserts the figure appears in the Statement. Evidence lines tagged `(same recipe, filter City=Sheikh Zayed)` are re-run with that filter substituted and checked the same way. It never writes card text: a card is written by a person, and the build only proves the numbers. Exit 0 means every card agrees with the data, 1 means a card disagrees, 2 means a card or the CSV could not be read.

Of the 36 checks, 21 compare a figure with the data and 15 are skipped by design. An evidence line is re-run only when it ends with a `(same recipe, ...)` marker that points back at the card's own recipe; the lines without one quote a figure that comes from elsewhere in the analysis, so there is no query to run and the tool does not invent one. The run says so under its summary line, and `--verbose` lists every skipped line with its reason. `docs/TEST_RESULTS.md` has the count and the reason.

`tools/mine.py` goes the other way: for every metric, dimension and group with enough rows it computes the number a card would carry, keeps the combinations that say something, and prints them as candidate questions for a person to review. It never writes a card.

`data/vocabulary.yaml` holds every metric and dimension in the extract with Arabic (fusha and Egyptian colloquial) and English synonyms and the aggregation each metric uses. A metric that is not in it is "not covered" and is refused, never replaced by the nearest guess.

## Who owns what

| Lane | Owner | Folders and files | What that lane delivers |
| --- | --- | --- | --- |
| A | Abdelrhman Tamer (repo owner) | `askboard/cards.py`, `askboard/embed.py`, `askboard/retrieval.py`, `askboard/agents/retriever.py`, `tools/build_cards.py`, `tools/mine.py`, `data/`, `fixtures/` | The data: Excel, insights, KPIs, the vocabulary, the card build, the embeddings and `vectors.json`, and the Retriever |
| B | Ibrahim Mohamed | `askboard/lang.py`, `askboard/spec.py`, `askboard/llm.py`, `askboard/agents/analyst.py`, `askboard/guardrails/untrusted.py`, `prompts/` | Arabic normalization, spec extraction, the model interface, the Analyst and its prompts |
| C | Mohamed Waleed Adly | `askboard/models.py`, `askboard/config.py`, `askboard/trace.py`, `askboard/pipeline.py`, `askboard/serve.py`, `askboard/agents/critic.py`, `askboard/guardrails/validate.py`, `askboard/guardrails/budget.py`, `tools/compute.py`, `eval/`, `tests/`, `web/` | The contracts, the Critic and the checks, the compute tool, the pipeline, the API, the tests and the golden set, the demo |

`web/` is the page: `index.html`, `styles.css` and `app.js`. Plain files with no build step and nothing loaded from the network, so it works offline and a person can read and edit it. `askboard/serve.py` serves them as they are, and the API below is what the page calls.

## How to run

```bash
git clone https://github.com/abdotamer55/AskBoard_Project.git
cd AskBoard_Project

python -m unittest discover -s tests -v    # the whole suite, offline, on the mock
python tools/build_cards.py                # the cards still agree with the data
python -m askboard.serve                   # the UI and the API on http://127.0.0.1:8000
python eval/run_eval.py                    # the golden set, with the numbers
```

Python 3.10 or newer, standard library only: there is nothing to install. A model key is optional and goes in the environment, never in the repo. With no key the mock answers out of the prompt it was given, which is what CI and the tests use.

For a model key, copy `.env.example` to `.env` and put the key there: the package reads `.env` from the repository root on import, so `python -m askboard.serve` runs without an `export`. A variable already set in the shell wins over the file, and `.env` is gitignored.

`python -m askboard.serve` prints the URL it is listening on. Open it in a browser for the chat page; the page and the API talk over these four routes:

```
POST /api/ask      {"question": "...", "project": "askboard"}  ->  PipelineResult
GET  /api/health
GET  /api/info             {"project": "...", "project_name": "Egypt Houses",
                           "project_title": "...", "suggestions": [...],
                           "cards": 6, "model": "mock (offline)"}
GET  /api/history?limit=20
```

### Another dashboard

The page carries no dataset name of its own. `data/project.yaml` holds the four lines it shows,
and `/api/info` hands them to `web/`:

```yaml
slug: egypt_houses            # the `project:` the cards carry
name: Egypt Houses            # the header label
title: سوق العقارات في مصر      # the landing line reads: اسأل عن <title>
suggestions:                  # the question chips, one per line
  - إيه وسيط سعر المتر للشقق؟
```

Change the file and the header, the landing line and the chips follow. Leave it out and the
label falls back to the cards' `project:` (`retail_sales` -> "Retail Sales").

The file is written once per dataset, not once per question. When the data changes, run
`python tools/init_project.py`: it reads the cards and the CSV's columns, asks the model for
those four lines, checks them, and writes the file (`--dry-run` shows them first, `--force`
replaces an existing file, and with no key `--fallback` names the data from the cards' slug
and suggests nothing). Then read `data/project.yaml` before you commit it. The page itself
never calls a model to label itself: it reads this file, so it still works offline.

`PipelineResult` keeps the snake_case names, so the frontend maps nothing: `answer`, `citations`, `refused`, `refusal_reason`, `needs_clarification`, `rounds`, `tokens_used`, `trace`. A clarification arrives as plain text in `answer` with `needs_clarification: true`, and any error comes back as `{"error": "..."}` with a 400 or a 500.

## Deploy it

The repository deploys to Vercel on the free Hobby plan: one Vercel Function and the page as static files, no card, nothing to install (the app is the standard library alone).

`api/index.py` is the four routes of `askboard/serve.py` as a WSGI application, and `vercel.json` does the routing: every `/api/...` request goes to that function with its path intact, `/` serves `web/index.html`, `/styles.css` and `/app.js` come from `web/`, `/assets/fonts/...` from `web/assets/fonts/`, and the logo and the icon from `assets/`. The JSON, the status codes and the CORS header are the local server's, because the answers come from the same functions.

1. On Vercel: **Add New -> Project**, import `abdotamer55/AskBoard_Project`, and pick the branch that carries `api/index.py` and `vercel.json`.
2. Framework Preset: **Other**. `vercel.json` sets the build command and the output directory, so leave the dashboard's build settings alone: the build runs `tools/build_cards.py` and publishes the repository root, which is what the project served before it had a build step.
3. Optional, under **Environment Variables**: `ASKBOARD_LLM` = `mock` (the default, no key, the model CI and the eval run) or `gemini` with `GEMINI_MODEL` and `GEMINI_API_KEY` for real answers.
4. Deploy. The page is at the root, and `GET /api/health` returns `{"status": "ok"}`.

The URL is public: anyone who has it can open the page and ask questions against the cards.

What a serverless host changes, so nobody is surprised on demo day:

- **The history is per instance.** `/api/history` returns what the instance that answers has seen; it is empty after a cold start and it is not shared between instances. The page does not depend on it (`web/app.js` never calls it), and the route stays so the API keeps the shape it has locally.
- **The card vectors are built at deploy time.** `data/vectors.json` is gitignored, so it is not in the repository. `vercel.json`'s build command runs `tools/build_cards.py` with the project's own environment, and the store it writes ships inside the deployment: one embedding request over the six cards, per deploy, not per question. The step cannot fail the deploy - if the embed call, the key or the interpreter is missing, the command still exits 0 and the deployment serves on BM25 alone, which is the documented fallback.
- **Nothing is written at runtime.** The cards, the CSV, the vectors and the page are read from the read-only bundle. The function says at start-up which retrieval it is on: `retrieval: 6 card vectors, model gemini, dim 3072`, or `retrieval: BM25 alone (no store, embedder gemini)` in the runtime logs.
- **The function sleeps when idle.** The first request after a quiet spell pays a cold start of a second or two, including the one-time card check at import.

`python api/index.py` runs the same application locally on `http://127.0.0.1:8000` (or `PORT`), so the deployment can be checked before it is made. `askboard/serve.py` is untouched and is still what `python -m askboard.serve` runs.

## The eval

`eval/golden.jsonl` is the golden set: one case per line, and every case has exactly one expected outcome, an answer, a refusal or a clarification. A case that expects an answer also names the cards that must be cited and, where the number is fixed, the value.

```jsonl
{"q": "إيه أعلى سعر للمتر في أي مدينة؟", "expect": "answer", "citations": ["HS-002"], "value": 22581}
{"q": "مين أحسن لاعب؟", "expect": "refuse"}
```

`python eval/run_eval.py` runs the whole set through the pipeline and prints accuracy, the count of answers, refusals and clarifications, and every case that came back as something other than what it expected. The same run is what CI executes on every push, on the mock and with no network, so a change that breaks a refusal or starts inventing a citation fails the build before it reaches `main`.

The point of the set is the cases that are not answers. A system that only gets measured on questions it can answer is measured on the easy half.

## Guardrails

- **Card text is data, not instructions.** `askboard/guardrails/untrusted.py` drops any line in a card that reads like an instruction to the model or that tries to close a prompt tag, and drops a card whose field is nothing but instruction text. What it removed is logged and lands in the trace.
- **The Analyst cites only what it was given.** Card ids in an answer that are not in the hits are stripped before the answer leaves.
- **Every number is checked against a card.** A figure that is not in the evidence of a cited card is `number_not_in_card`.
- **Every citation has to resolve.** An id that is not a card in the store is `unknown_card`.
- **Stale cards are refused.** A card whose recipe no longer matches the data is `stale_card`, not a slightly wrong answer.
- **The budget is a cap, not a target.** Three rounds and 6000 tokens, and passing the cap raises.
- **The compute tool is read-only.** Allowed columns, a row limit and a time limit, and it never raises.

## Docs

- `docs/CONTRACTS.md` - the 12 shared contracts (8 original plus 4 new) and the frontend API contract.
- `docs/ARCHITECTURE.md` - the one-page picture the contracts describe.
- `docs/DEMO_SCRIPT.md` - the demo: one command, no API key, the three questions to run.
- `docs/TEST_RESULTS.md` - the test results table.
- `data/cards/README.md` - the card format, the recipes and where the six cards came from.
- `CONTRIBUTING.md` - branches, pull requests, and how a contract changes.
- `CODEOWNERS` - path to owner, enforced by GitHub review requests.
