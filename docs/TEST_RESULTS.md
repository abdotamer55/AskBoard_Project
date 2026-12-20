<!-- owner: C | the test results table for the report -->

# Test results

| Check | Command | Result |
| ----- | ------- | ------ |
| Unit and contract tests | `python -m unittest discover -s tests` | 263 tests, all pass |
| Cards agree with the data | `python tools/build_cards.py --check` | 6 cards, 36 checks, 21 pass, 0 fail, 15 skipped |
| Golden set (offline mock) | `python eval/run_eval.py` | cases: 17   passed: 17   accuracy: 100% |

CI runs all three on every push and pull request.

## Known behaviour: the budget cap

`pipeline.run` lets `BudgetExceeded` escape instead of turning it into a refusal. That is
deliberate: contract 8 (`docs/CONTRACTS.md`) says the pipeline may not exceed the cap and may
not swallow the exception, so the API layer (`askboard/serve.py`) is where it becomes a refusal
(`budget_exceeded`). `eval/run_eval.py` calls the pipeline directly, so a golden case that trips
the cap fails the eval run instead of reporting a refusal. Changing this needs a contract
change, not a code change.

Golden set output:

```
cases: 17   passed: 17   accuracy: 100%
expected  answers=7 refusals=8 clarifications=2
got       answers=7 refusals=8 clarifications=2
rounds: 13   tokens: 23362   (model: mock)
```
