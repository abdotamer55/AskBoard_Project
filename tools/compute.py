# owner: C | read-only compute over the data, allowed columns only, row and time limit (contract 10)
"""compute(recipe, params) -> ComputeResult. Never raises: a failure is ``ok=False``.

It reuses the recipe engine in tools/build_cards.py, so the number the model is
handed is computed the same way the card build checks the cards.
"""

from __future__ import annotations

import re
import sys
import threading
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from askboard.models import ComputeResult  # noqa: E402
from tools import build_cards as bc  # noqa: E402

__all__ = ["ALLOWED_COLUMNS", "MAX_ROWS", "TIME_LIMIT", "compute", "load_table_cached"]

ALLOWED_COLUMNS = frozenset({
    "Type", "Price", "Bedrooms", "Bathrooms", "Area", "Furnished", "Level",
    "Compound", "Payment_Option", "Delivery_Date", "Delivery_Term", "City",
})
MAX_ROWS = 100_000   # the table may not be bigger than this
TIME_LIMIT = 2.0     # seconds
_DATA_DIR = ROOT / "data"
_IDENT = re.compile(r"[A-Za-z_]\w*")


def _fail(query: str, error: str) -> ComputeResult:
    return ComputeResult(value=None, query=query, rows=0, ok=False, error=error)


@lru_cache(maxsize=4)
def load_table_cached(path: str):
    """The data table, read once per process and shared (compute and the stale check use it)."""
    return bc.load_table(Path(path))  # never written


def _run(recipe: dict, params: dict) -> ComputeResult:
    parsed = bc.Recipe.from_dict(recipe)
    filters = {**parsed.filters, **params}
    # A share is a share of its slice, and the model has to be told which slice
    # that is or it will describe the number as a share of the whole market.
    base = bc.share_base(parsed, params) if parsed.agg == "share" else parsed.base_filters
    query = f"{parsed.agg}({parsed.value or '*'}) filters={filters}"
    if parsed.agg == "share":
        query += f" of {base}"

    path = (ROOT / parsed.table).resolve()
    if path.parent != _DATA_DIR.resolve():
        return _fail(query, "table is outside data/")

    used = set(parsed.filters) | set(parsed.base_filters) | set(parsed.group_by) | set(params)
    used |= set(_IDENT.findall(parsed.value or ""))
    blocked = sorted(used - ALLOWED_COLUMNS)
    if blocked:
        return _fail(query, f"column not allowed: {', '.join(blocked)}")

    table = load_table_cached(str(path))
    if len(table.rows) > MAX_ROWS:
        return _fail(query, f"row limit: {len(table.rows)} > {MAX_ROWS}")

    result = bc.compute(parsed, table, overrides={k: str(v) for k, v in params.items()})
    return ComputeResult(value=result.value, query=query, rows=result.rows_used, ok=True, error=None)


def compute(recipe: dict, params: dict | None = None) -> ComputeResult:
    """Run `recipe` over the data with `params` overriding its filters. Never raises."""
    params = dict(params or {})
    box: dict = {}

    def work() -> None:
        try:
            box["result"] = _run(recipe, params)
        except Exception as exc:  # noqa: BLE001 - the contract says it never raises
            box["result"] = _fail(str(recipe.get("agg", "?")) if isinstance(recipe, dict) else "?", f"{type(exc).__name__}: {exc}")

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(TIME_LIMIT)
    if thread.is_alive():
        return _fail("?", f"time limit: {TIME_LIMIT}s")
    return box["result"]
