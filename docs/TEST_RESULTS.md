<!-- owner: C | the test results table for the report -->

# Test results

Verified on branch `a/vercel`, 25 December 2026, Python 3.10, offline: no network
and no model key, so every figure below comes from the mock model.

| Check | Command | Result |
| ----- | ------- | ------ |
| Unit and contract tests | `python -m unittest discover -s tests` | 393 tests, all pass |
| Cards agree with the data | `python tools/build_cards.py --check` | 6 cards, 36 checks, 21 pass, 0 fail, 15 skipped |
| Golden set (offline mock) | `python eval/run_eval.py` | cases: 17   passed: 17   accuracy: 100% |

CI runs all three on every push and pull request (`.github/workflows/ci.yml`),
after compiling every module.

## Why 15 of the 36 card checks are skipped

`tools/build_cards.py` compares a figure with the data in two places, and both
need a recipe to re-run:

- the card's **headline** number, from the recipe in its frontmatter: 6 checks;
- an **evidence line**, when the line ends with a marker that points back at
  that recipe - `(same recipe, filter City=Sheikh Zayed)`, `(same recipe, no
  city filter)`, `(same recipe with agg=share, filter ...)`: 15 checks.

The other 15 evidence lines carry no marker, so there is no query to re-run and
nothing to compare. They quote a figure that comes from elsewhere in the
analysis - a share of a total another line states, a city ranking, the gap
between two cities - and re-deriving one would mean guessing a recipe the card
does not give. The tool does not guess, and it does not count them as passing:
they are `SKIP`. 6 + 15 + 15 = 36, and 0 fail is the number that matters.

The skip is not silent. The run prints the reason under its summary line, and
`--verbose` prints one line per skipped check with that reason.

## Golden set output

```
cases: 17   passed: 17   accuracy: 100%
expected  answers=7 refusals=8 clarifications=2
got       answers=7 refusals=8 clarifications=2
rounds: 7   tokens: 12549   (model: mock)
```

## Known behaviour: the budget cap

`pipeline.run` lets `BudgetExceeded` escape instead of turning it into a refusal. That is
deliberate: contract 8 (`docs/CONTRACTS.md`) says the pipeline may not exceed the cap and may
not swallow the exception, so the API layer (`askboard/serve.py`) is where it becomes a refusal
(`budget_exceeded`). `eval/run_eval.py` calls the pipeline directly, so a golden case that trips
the cap fails the eval run instead of reporting a refusal. Changing this needs a contract
change, not a code change.

## What this table does not cover

- **A real model.** Every number here is the mock. The live deployment runs
  `ASKBOARD_LLM=gemini`; it is checked by asking it, not by this table.
- **The vector half of retrieval.** `data/vectors.json` is gitignored, so CI and
  a fresh clone retrieve with BM25 alone, and the golden set above is a BM25
  run. With a store present, the 0.6 BM25 / 0.4 vectors mix leaves all 17 cases
  as expected (checked locally with a stand-in embedder on 25 December 2026, 7
  rounds and 12,999 tokens); the quality of a real embedding model's vectors is
  not something the golden set measures. The deployed bundle does carry a real
  store, built by the deploy (6 cards, model gemini, dim 3072), so the live
  deployment retrieves hybrid while CI stays on BM25. The live checks on 25
  December 2026: the four chips answer with the right cards, the computed Maadi
  slice answers 9,403 EGP and carries no sentence about another slice,
  `What is the rental yield in Cairo?` and `Who is the best player?` refuse with
  `metric_not_covered` and 0 tokens, and `إيه الوضع في السوق؟` asks one
  clarifying question.
