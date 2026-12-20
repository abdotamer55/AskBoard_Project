<!-- owner: C | the test results table for the report -->

# Test results

| Check | Command | Result |
| ----- | ------- | ------ |
| Unit and contract tests | `python -m unittest discover -s tests` | 243 tests, all pass |
| Cards agree with the data | `python tools/build_cards.py --check` | 6 cards, 36 checks, 21 pass, 0 fail, 15 skipped |
| Golden set (offline mock) | `python eval/run_eval.py` | cases: 17   passed: 17   accuracy: 100% |

CI runs all three on every push and pull request.

Golden set output:

```
cases: 17   passed: 17   accuracy: 100%
expected  answers=7 refusals=8 clarifications=2
got       answers=7 refusals=8 clarifications=2
rounds: 13   tokens: 23791   (model: mock)
```
