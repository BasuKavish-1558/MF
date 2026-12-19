"""Cash flows for XIRR (L4). Sign convention: money invested is negative, money received is
positive; the terminal value is positive at the as-on date.

- :func:`fund_cashflows`: every flow of one fund (BUY/SWITCH_IN negative, REDEEM/SWITCH_OUT
  positive) plus the terminal value. Its sum equals the fund's ``total_gain``.
- :func:`portfolio_cashflows`: external flows only (BUY, REDEEM) plus the terminal values;
  switches are internal and excluded.
- :func:`group_cashflows`: the fund flows of several funds merged and sorted by date.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from core.models import ModelError
from core.utils import to_date

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

FUND_FLOW_TYPES = ("BUY", "SWITCH_IN", "REDEEM", "SWITCH_OUT")
EXTERNAL_TYPES = ("BUY", "REDEEM")


_POSITIONS: list = []  # [frame, n_rows, {fund_key: row positions}]: one slot


def fund_rows(transactions: pd.DataFrame, fund_key: str) -> pd.DataFrame:
    """The rows of one fund, in ledger order. The fund -> row-position index is built once per
    transactions frame (frames are never mutated after the model is built)."""
    if not (_POSITIONS and _POSITIONS[0] is transactions
            and _POSITIONS[1] == len(transactions)):  # fmt: skip
        index: dict[str, list[int]] = {}
        for i, k in enumerate(transactions["fund_key"].tolist()):
            index.setdefault(k, []).append(i)
        _POSITIONS[:] = [transactions, len(transactions),
                         {k: np.asarray(v, dtype=np.intp) for k, v in index.items()}]  # fmt: skip
    pos = _POSITIONS[2].get(fund_key)
    return transactions.iloc[pos] if pos is not None else transactions.iloc[0:0]


def _flows(
    model: PortfolioModel, types: tuple[str, ...], end: date, fund_key: str | None = None
) -> list[tuple[date, float]]:
    """Signed (date, amount) of the transactions of ``types`` on or before ``end``."""
    if fund_key is not None:  # runs once per fund and per group: plain tuples, no pandas
        return [(d, float(a)) for t, d, a in fund_tuples(model.transactions, fund_key)
                if t in types and d <= end]  # fmt: skip
    tx = model.transactions
    mask = tx["type"].isin(types) & tx["date"].notna()
    dates, amounts = tx["date"][mask], tx["amount"][mask]
    return [(d, float(a)) for d, a in zip(dates, amounts, strict=True) if d <= end]


_TUPLES: list = []  # [frame, n_rows, {fund_key: [(type, date, amount)]}]: one slot


def fund_tuples(transactions: pd.DataFrame, fund_key: str) -> list[tuple]:
    """(type, date, amount) of the fund's typed, dated rows in ledger order (memoised per
    transactions frame, like :func:`fund_rows`; treat the list as read-only)."""
    if not (_TUPLES and _TUPLES[0] is transactions and _TUPLES[1] == len(transactions)):
        out: dict[str, list[tuple]] = {}
        tx = transactions
        ok = (tx["type"].notna() & tx["date"].notna()).tolist()
        for keep, k, t, d, a in zip(ok, tx["fund_key"].tolist(), tx["type"].tolist(),
                                    tx["date"].tolist(), tx["amount"].tolist(), strict=True):  # fmt: skip
            if keep:
                out.setdefault(k, []).append((t, d, a))
        _TUPLES[:] = [transactions, len(transactions), out]
    return _TUPLES[2].get(fund_key, [])


def _terminal(model: PortfolioModel, fund_key: str) -> float:
    h = model.holdings
    hit = np.flatnonzero(h["fund_key"].to_numpy(dtype=object) == fund_key)  # numpy, not pandas
    if not len(hit):
        raise ModelError(f"No holding {fund_key!r} in the model.")
    value = h["current_value"].to_numpy()[hit[0]]
    return 0.0 if value is None or pd.isna(value) else float(value)  # NaN -> 0


def fund_cashflows(
    fund_key: str, model: PortfolioModel, as_on: date | None = None
) -> list[tuple[date, float]]:
    """Dated flows of one fund, oldest first, ending with the terminal value (if any)."""
    end = model.as_on if as_on is None else to_date(as_on)
    flows = _flows(model, FUND_FLOW_TYPES, end, fund_key)
    value = _terminal(model, fund_key)
    if value:
        flows.append((end, value))
    return sorted(flows, key=lambda x: x[0])


def portfolio_cashflows(
    model: PortfolioModel, as_on: date | None = None
) -> list[tuple[date, float]]:
    """External flows of the whole portfolio plus the sum of terminal values."""
    end = model.as_on if as_on is None else to_date(as_on)
    flows = _flows(model, EXTERNAL_TYPES, end)
    value = float(model.holdings["current_value"].fillna(0.0).sum())
    if value:
        flows.append((end, value))
    return sorted(flows, key=lambda x: x[0])


def group_cashflows(
    model: PortfolioModel, fund_keys: list[str], as_on: date | None = None
) -> list[tuple[date, float]]:
    """Merged, date-sorted fund cash flows of ``fund_keys`` (for a group XIRR)."""
    merged: list[tuple[date, float]] = []
    for key in dict.fromkeys(fund_keys):
        merged.extend(fund_cashflows(key, model, as_on))
    return sorted(merged, key=lambda x: x[0])
