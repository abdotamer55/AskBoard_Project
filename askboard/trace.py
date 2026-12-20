# owner: C | the TraceEvent shape and the fixed step names (contract 5)
"""One trace per run. The frontend, the eval and the tests read only this."""

from __future__ import annotations

from askboard.models import TRACE_STEPS

__all__ = ["Trace"]


class Trace:
    """Ordered events shaped like contract 5: {"step", "round", "ok", "note"}."""

    def __init__(self) -> None:
        self._events: list[dict] = []

    def add(self, step: str, ok: bool, note: str = "", round: int = 0) -> None:
        if step not in TRACE_STEPS:  # a new step name is a contract change
            raise ValueError(f"unknown trace step {step!r}; allowed: {', '.join(TRACE_STEPS)}")
        self._events.append({"step": step, "round": int(round), "ok": bool(ok), "note": str(note)})

    def events(self) -> list[dict]:
        return [dict(event) for event in self._events]
