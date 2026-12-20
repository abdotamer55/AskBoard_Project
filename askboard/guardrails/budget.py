# owner: C | the cap: 3 rounds and 6000 tokens, raises BudgetExceeded (contract 8)
"""The budget is a cap, not a target. Passing it raises; nothing catches it quietly."""

from __future__ import annotations

from askboard import config

__all__ = ["Budget", "BudgetExceeded"]


class BudgetExceeded(Exception):
    """Raised when a run passes MAX_ROUNDS or MAX_TOKENS."""

    def __init__(self, message: str, rounds: int = 0, tokens: int = 0) -> None:
        super().__init__(message)
        self.rounds = rounds
        self.tokens = tokens


class Budget:
    """Counts rounds and tokens for one question. The limits default to config's."""

    def __init__(self, max_rounds: int | None = None, max_tokens: int | None = None) -> None:
        self.max_rounds = config.MAX_ROUNDS if max_rounds is None else max_rounds
        self.max_tokens = config.MAX_TOKENS if max_tokens is None else max_tokens
        self.rounds = 0
        self.tokens = 0

    def start_round(self) -> None:
        if self.rounds >= self.max_rounds:
            raise BudgetExceeded(f"more than {self.max_rounds} rounds", self.rounds, self.tokens)
        self.rounds += 1

    def charge(self, tokens: int) -> None:
        """Add tokens spent; raises as soon as the total passes the cap."""
        self.tokens += max(0, int(tokens))
        if self.tokens > self.max_tokens:
            raise BudgetExceeded(f"more than {self.max_tokens} tokens", self.rounds, self.tokens)
