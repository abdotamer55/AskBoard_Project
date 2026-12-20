<!-- owner: C | the test results table for the report -->

# Test results

| Check | Command | Result |
| ----- | ------- | ------ |
| Unit and contract tests | `python -m unittest discover -s tests` | 234 tests, all pass |
| Cards agree with the data | `python tools/build_cards.py --check` | see CI |
| Golden set | `python eval/run_eval.py` | cases: 17   passed: 14   accuracy: 82% |

Golden set output:

```
cases: 17   passed: 14   accuracy: 82%
expected  answers=7 refusals=8 clarifications=2
got       answers=5 refusals=7 clarifications=5
rounds: 11   tokens: 20120   (model: mock)
FAIL  'Which city has the highest median price per m2?': expected answer, got clarify
FAIL  'إيه أعلى سعر للمتر في أي مدينة؟': expected answer, got clarify
FAIL  'What is the weather in Cairo today?': expected refuse, got clarify
```
