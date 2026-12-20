# owner: C | runs the golden set and prints accuracy and clarification counts
"""Run eval/golden.jsonl through the pipeline and print the numbers.

    python eval/run_eval.py              # offline, on the mock model
    python eval/run_eval.py --llm gemini # a real model (key from the environment)

Exit code 0 when every case matches, 1 otherwise, so CI can gate on it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from askboard import pipeline  # noqa: E402
from askboard.guardrails.budget import BudgetExceeded  # noqa: E402
from askboard.llm import get_llm  # noqa: E402

GOLDEN = Path(__file__).with_name("golden.jsonl")
_AR = str.maketrans("٠١٢٣٤٥٦٧٨٩٬٫", "0123456789,.")


def load_cases(path: Path = GOLDEN) -> list[dict]:
    cases = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        case = json.loads(line)
        kinds = ("answer", "refuse", "clarify")
        if case.get("expect") not in kinds or case.get("mock_expect", "refuse") not in kinds or not case.get("q"):
            raise ValueError(f"{path.name}:{number}: a case needs q and one expect (answer, refuse, clarify)")
        cases.append(case)
    return cases


def outcome(question: str, llm) -> tuple[str, "pipeline.PipelineResult | None"]:
    try:
        result = pipeline.run(question, llm=llm)
    except BudgetExceeded:
        return "refuse", None
    if result.needs_clarification:
        return "clarify", result
    return ("refuse" if result.refused else "answer"), result


def expected_for(case: dict, llm) -> str:
    """The offline mock quotes one card line and can never state a computed value, so a
    case that needs a real model carries `mock_expect`, used only when the model is the mock."""
    if getattr(llm, "name", "") == "mock" and "mock_expect" in case:
        return case["mock_expect"]
    return case["expect"]


def judge(case: dict, got: str, result, expect: str | None = None) -> str | None:
    """None when the case passes, otherwise what went wrong."""
    expect = expect or case["expect"]
    if got != expect:
        return f"expected {expect}, got {got}"
    if got != "answer" or expect != "answer":
        return None
    missing = set(case.get("citations", [])) - set(result.citations)
    if missing:
        return f"missing citations {sorted(missing)}"
    if "value" in case:
        body = result.answer.translate(_AR).replace(",", "")
        if f"{case['value']:g}" not in body and str(case["value"]) not in body:
            return f"value {case['value']} not in the answer"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--llm", default=None, help="mock (default), openai or gemini")
    args = parser.parse_args(argv)
    llm = get_llm(args.llm)

    counts = {"answer": 0, "refuse": 0, "clarify": 0}
    expected = {"answer": 0, "refuse": 0, "clarify": 0}
    failures, rounds, tokens = [], 0, 0
    cases = load_cases()
    if not cases:  # an empty golden set proves nothing: say so instead of dividing by zero
        print(f"{GOLDEN.name} has no cases, so there is nothing to score")
        return 1
    for case in cases:
        got, result = outcome(case["q"], llm)
        want = expected_for(case, llm)
        counts[got] += 1
        expected[want] += 1
        if result is not None:
            rounds, tokens = rounds + result.rounds, tokens + result.tokens_used
        problem = judge(case, got, result, want)
        if problem:
            failures.append((case["q"], problem))

    passed = len(cases) - len(failures)
    print(f"cases: {len(cases)}   passed: {passed}   accuracy: {passed / len(cases):.0%}")
    print(f"expected  answers={expected['answer']} refusals={expected['refuse']} clarifications={expected['clarify']}")
    print(f"got       answers={counts['answer']} refusals={counts['refuse']} clarifications={counts['clarify']}")
    print(f"rounds: {rounds}   tokens: {tokens}   (model: {getattr(llm, 'name', type(llm).__name__)})")
    for question, problem in failures:
        print(f"FAIL  {question!r}: {problem}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
