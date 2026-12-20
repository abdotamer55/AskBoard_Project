# owner: C | accept or reject with a reason from the closed list (contract 4)
"""The Critic has the last word. It checks; it never rewrites."""

from __future__ import annotations

from askboard.guardrails import validate
from askboard.models import AnalystOutput, Hit, Verdict

__all__ = ["run"]

_HINTS = {
    "empty_answer": "The answer was empty. Answer from the cards.",
    "no_citation": "Cite the card you used, as [HS-001], after each claim.",
    "unknown_card": "You cited an id that was not given. Cite only ids from the cards provided.",
    "number_not_in_card": "A number in the answer is not in the evidence of a cited card. Use only numbers the cards (or the computed value) contain, unchanged.",
    "stale_card": "A cited card no longer matches the data. Do not answer from it.",
    "missing_so_what": "A cited card has no 'so what'. Do not answer from it.",
    "off_question": "The answer does not address the question asked. Answer the metric and slice that were asked, and state the computed value if one was given.",
}


def run(question: str, output: AnalystOutput, hits: list[Hit]) -> Verdict:
    reasons = validate.check(question, output, hits)
    return Verdict(
        accepted=not reasons,
        reasons=reasons,
        retry_hint=" ".join(_HINTS[r] for r in reasons),
    )
