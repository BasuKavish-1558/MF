"""Daily value-vs-invested series (L4), vectorised with numpy / pandas.

Units and cost step on transaction dates. NAVs come from the cached history and are forward
filled only (never back-filled before a scheme's first NAV, so such days are NaN). The last
point of the series uses the NAV each holding is valued at (``nav_as_on``), so the final row
equals the sum of the holdings' values.

- :func:`holding_series`: DataFrame[date, units, nav, value, net_invested_cum, cost_basis];
  ``net_invested_cum`` = -cumsum of the fund's signed flows (invested minus withdrawn).
- :func:`portfolio_series`: DataFrame[date, value, external_invested_cum, gain, gain_pct,
  n_holdings] over model-valued holdings only; external flows are BUY and REDEEM. The default
  call (whole history, business days) is memoised for the last model it saw, checked by the
  identity of the frames it reads (a model is never mutated after it is built); each caller
  gets its own copy.
"""

from __future__ import annotations

import weakref
from collections import defaultdict
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from core.cashflows import EXTERNAL_TYPES, FUND_FLOW_TYPES
from core.models import ModelError
from core.utils import to_date

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

SERIES_COLUMNS = ["date", "units", "nav", "value", "net_invested_cum", "cost_basis"]
PORTFOLIO_COLUMNS = ["date", "value", "external_invested_cum", "gain", "gain_pct", "n_holdings"]

_PORTFOLIO_MEMO: list = []  # [weakref to the model, the inputs it read, frame]: one slot


def _grid(model: PortfolioModel, start: Any, end: Any, freq: str) -> pd.DatetimeIndex:
    stop = model.as_on if end is None else to_date(end)
    if start is None:
        dates = [d for d in model.transactions["date"] if d is not None]
        begin = min(dates) if dates else stop
    else:
        begin = to_date(start)
    idx = pd.DatetimeIndex(pd.date_range(pd.Timestamp(begin), pd.Timestamp(stop), freq=freq))
    end_ts = pd.Timestamp(stop)
    if len(idx) == 0 or idx[-1] < end_ts:
        idx = idx.append(pd.DatetimeIndex([end_ts]))
    return idx


def _events_by_fund(model: PortfolioModel) -> dict[str, dict[str, np.ndarray]]:
    ev = model.events_df.sort_values(["date", "seq"], kind="stable")
    out: dict[str, dict[str, np.ndarray]] = {}
    for key, grp in ev.groupby("fund_key", sort=False):
        out[str(key)] = {
            "dates": pd.to_datetime(grp["date"]).to_numpy(),
            "units": grp["units_after"].to_numpy(float),
            "cost": grp["cost_after"].to_numpy(float),
        }
    return out


def _flows_by_fund(model: PortfolioModel) -> dict[str, list[tuple[pd.Timestamp, float]]]:
    out: dict[str, list[tuple[pd.Timestamp, float]]] = defaultdict(list)
    for rec in model.transactions.to_dict("records"):
        if rec["type"] in FUND_FLOW_TYPES and rec["date"] is not None:
            out[str(rec["fund_key"])].append((pd.Timestamp(rec["date"]), float(rec["amount"])))
    return out


def _step(values: np.ndarray, dates: np.ndarray, idx: pd.DatetimeIndex) -> np.ndarray:
    """Value of the last event on or before each grid date (0 before the first event)."""
    if len(dates) == 0:
        return np.zeros(len(idx))
    pos = np.searchsorted(dates, idx.to_numpy(), side="right") - 1
    return np.where(pos >= 0, values[np.clip(pos, 0, None)], 0.0)


def _cum_by_day(pairs: list[tuple[pd.Timestamp, float]], idx: pd.DatetimeIndex) -> np.ndarray:
    if not pairs:
        return np.zeros(len(idx))
    daily = pd.Series([a for _, a in pairs], index=[d for d, _ in pairs]).groupby(level=0).sum()
    cum = daily.sort_index().cumsum()
    return cum.reindex(idx, method="ffill").fillna(0.0).to_numpy(float)


def _navs(model: PortfolioModel, key: str, row: pd.Series, idx: pd.DatetimeIndex) -> np.ndarray:
    hist = model.histories.get(key)
    if hist is None or hist.empty:
        navs = np.full(len(idx), np.nan)
    else:
        series = pd.Series(hist["nav"].to_numpy(float),
                           index=pd.DatetimeIndex(pd.to_datetime(hist["date"])))  # fmt: skip
        navs = np.array(series.reindex(idx, method="ffill").to_numpy(float), dtype=float)
    nav_as_on = row["nav_as_on"]
    if pd.notna(nav_as_on) and idx[-1] == pd.Timestamp(model.as_on):
        navs[-1] = float(nav_as_on)
    return navs


def _arrays(model: PortfolioModel, key: str, row: pd.Series, idx: pd.DatetimeIndex,
            events: dict, flows: dict, net: bool = True) -> dict[str, np.ndarray]:  # fmt: skip
    ev = events.get(key, {"dates": np.array([], dtype="datetime64[ns]"),
                          "units": np.array([]), "cost": np.array([])})  # fmt: skip
    units = _step(ev["units"], ev["dates"], idx)
    cost = _step(ev["cost"], ev["dates"], idx)
    navs = _navs(model, key, row, idx)
    value = np.where(units > 1e-9, units * navs, 0.0)
    out = {"units": units, "nav": navs, "value": value, "cost": cost}
    if net:  # the holding series' net invested; the portfolio series does not use it
        signed = [(d, a) for d, a in flows.get(key, []) if d <= idx[-1]]
        out["net"] = -_cum_by_day(signed, idx)
    return out


def _model_rows(model: PortfolioModel) -> dict[str, pd.Series]:
    return {str(r["fund_key"]): r for _, r in model.holdings.iterrows()}


def holding_series(
    model: PortfolioModel, fund_key: str, start: Any = None, end: Any = None, freq: str = "B"
) -> pd.DataFrame:
    """Daily (business-day by default) series of one holding. See the module docstring."""
    rows = _model_rows(model)
    if fund_key not in rows:
        raise ModelError(f"No holding {fund_key!r} in the model.")
    if rows[fund_key]["value_source"] != "model":
        raise ModelError(f"{fund_key!r} is not modelled (valued from the sheet); no series.")
    idx = _grid(model, start, end, freq)
    arr = _arrays(model, fund_key, rows[fund_key], idx, _events_by_fund(model),
                  _flows_by_fund(model))  # fmt: skip
    return pd.DataFrame({
        "date": [d.date() for d in idx], "units": arr["units"], "nav": arr["nav"],
        "value": arr["value"], "net_invested_cum": arr["net"], "cost_basis": arr["cost"],
    }, columns=SERIES_COLUMNS)  # fmt: skip


def _inputs(model: PortfolioModel) -> tuple:
    return (model.transactions, model.holdings, model.events_df, model.as_on,
            tuple(model.histories.items()))  # fmt: skip


def _same_inputs(a: tuple, b: tuple) -> bool:
    """Frames compared by identity, the as-on date by value."""
    return (a[0] is b[0] and a[1] is b[1] and a[2] is b[2] and a[3] == b[3]
            and len(a[4]) == len(b[4])
            and all(ka == kb and va is vb for (ka, va), (kb, vb) in zip(a[4], b[4], strict=True)))  # fmt: skip


def portfolio_series(
    model: PortfolioModel, start: Any = None, end: Any = None, freq: str = "B"
) -> pd.DataFrame:
    """Daily portfolio value and external net invested over model-valued holdings.

    The default call is memoised (see the module docstring): ``analyze`` and the app's
    Overview ask for it several times per model."""
    if start is not None or end is not None or freq != "B":
        return _portfolio_series(model, start, end, freq)
    inputs = _inputs(model)
    slot = _PORTFOLIO_MEMO
    if slot and slot[0]() is model and _same_inputs(slot[1], inputs):
        return slot[2].copy()
    out = _portfolio_series(model, None, None, "B")
    _PORTFOLIO_MEMO[:] = [weakref.ref(model), inputs, out]
    return out.copy()


def _portfolio_series(model: PortfolioModel, start: Any, end: Any, freq: str) -> pd.DataFrame:
    rows = _model_rows(model)
    funds = [k for k, r in rows.items() if r["value_source"] == "model"]
    idx = _grid(model, start, end, freq)
    events = _events_by_fund(model)
    total = np.zeros(len(idx))
    count = np.zeros(len(idx), dtype=int)
    for key in funds:
        arr = _arrays(model, key, rows[key], idx, events, {}, net=False)
        total = total + arr["value"]
        count += (arr["units"] > 1e-9).astype(int)
    wanted = set(funds)
    external = [
        (pd.Timestamp(r["date"]), float(r["amount"]))
        for r in model.transactions.to_dict("records")
        if r["type"] in EXTERNAL_TYPES and r["date"] is not None and r["fund_key"] in wanted
    ]
    net_ext = -_cum_by_day(external, idx)
    gain = total - net_ext
    pct = np.where(net_ext > 0, gain / np.where(net_ext > 0, net_ext, 1.0), np.nan)
    return pd.DataFrame({
        "date": [d.date() for d in idx], "value": total, "external_invested_cum": net_ext,
        "gain": gain, "gain_pct": pct, "n_holdings": count,
    }, columns=PORTFOLIO_COLUMNS)  # fmt: skip
