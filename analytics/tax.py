"""Capital-gains tax ESTIMATES (L5). Reads ``config/tax_rules.yaml`` only; never hard-codes a rate.

Every output carries ``is_estimate=True`` and ``rules_version``. Simplifications (also in the
notes of each result): no surcharge; grandfathering (equity bought before 31-Jan-2018) and
indexation (debt sold under the old regime) are not modelled and are flagged; losses are netted
within each tax bucket only (no set-off across buckets, no carry-forward); the equity LTCG
exemption is applied once per financial year across all funds, to the highest-rate gains first.

Tax classes: a holding is ``equity`` (incl. ELSS and equity index funds), ``debt`` or
``other``; a lot then resolves to ``equity``, ``debt_specified`` (debt bought on/after
2023-04-01: slab rate, never long term) or ``debt_old_and_other`` (older debt, hybrids, FoFs,
gold, international). Term and regime follow the SALE date (as-on for unrealised gains).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pandas as pd

from analytics.common import AnalyticsWarning, awarn, fy_bounds, fy_of, rate
from core.utils import load_config, to_date

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

ADVICE_LABEL = "information, not advice"
NOTES = (
    "Estimates only: rates from config/tax_rules.yaml; surcharge not included.",
    "Switches are taxable sales: a switch-out realises gains like a redemption and is included.",
    (
        "Losses are netted within each tax bucket only; set-off across buckets and carry-forward "
        "are not modelled."
    ),
)
_INDEX_DEBT = ("gilt", "g-sec", "gsec", "sdl", "bond", "debt", "liquid", "money market")
_INDEX_OTHER = ("gold", "silver")


def rules() -> dict[str, Any]:
    return load_config("tax_rules")


def rules_version() -> str:
    return str(rules()["version"])


# ------------------------------------------------------------------------ classes
@dataclass(frozen=True)
class TaxClass:
    tax_class: str  # equity | debt | other
    elss: bool = False
    known: bool = True


def tax_class(holding: Mapping[str, Any], warnings: list[AnalyticsWarning] | None = None
              ) -> TaxClass:  # fmt: skip
    """The holding's tax class from its AMFI category ("<asset> Scheme - <category>")."""
    asset = str(holding.get("asset_class") or "").strip()
    cat = str(holding.get("sebi_category") or "").strip()
    name = str(holding.get("scheme_name") or holding.get("name") or "").lower()
    text = f"{asset} Scheme - {cat}" if asset or cat else ""
    for entry in rules()["tax_class_map"]:
        if text and str(entry["match"]).lower() in text.lower():
            cls = str(entry["class"])
            if cls == "equity_if_equity_index":
                if any(w in name for w in _INDEX_OTHER):
                    return TaxClass("other")
                if any(w in name for w in _INDEX_DEBT):
                    return TaxClass("debt")
                return TaxClass("equity")
            return TaxClass(cls, bool(entry.get("elss", False)))
    if warnings is not None:
        warnings.append(awarn("UNKNOWN_TAX_CLASS", holding.get("fund_key"),
                              f"No tax class for category {text or 'unknown'!r}; taxed as "
                              f"'other' (debt-like).", category=text))  # fmt: skip
    return TaxClass("other", known=False)


def lot_class(tc: TaxClass, open_date: date | None) -> str:
    """equity | debt_specified | debt_old_and_other for a lot of class ``tc``."""
    if tc.tax_class == "equity":
        return "equity"
    if tc.tax_class == "debt":
        start = to_date(rules()["debt_specified"]["from_purchase"])
        if open_date is not None and open_date >= start:
            return "debt_specified"
    return "debt_old_and_other"


@dataclass(frozen=True)
class Classification:
    lot_class: str
    term: str  # ST | LT
    regime: str  # e.g. "2024-07-23+" or "2018-04-01..2024-07-22"
    rate: float  # the rate used (slab -> the configured slab rate)
    rate_label: str  # "20%" or "slab"
    holding_days: int | None


def _regime(regimes: list[dict[str, Any]], day: date) -> dict[str, Any]:
    for r in regimes:
        start, end = to_date(r["from"]), to_date(r["to"]) if r.get("to") else None
        if day >= start and (end is None or day <= end):
            return r
    return regimes[0] if day < to_date(regimes[0]["from"]) else regimes[-1]


def _label(r: dict[str, Any]) -> str:
    return f"{r['from']}+" if not r.get("to") else f"{r['from']}..{r['to']}"


def classify(lc: str, open_date: date | None, sale_day: date) -> Classification:
    """ST / LT, regime and rate of a gain realised on ``sale_day`` from a lot of class ``lc``."""
    tr = rules()
    days = (sale_day - open_date).days if open_date is not None else None
    slab = float(tr["slab_rate"])
    if lc == "equity":
        eq = tr["equity"]
        reg = _regime(eq["regimes"], sale_day)
        lt = days is not None and days > int(eq["lt_days"])
        r = float(reg["ltcg"] if lt else reg["stcg"])
        return Classification(lc, "LT" if lt else "ST", _label(reg), r, f"{r:.4g}", days)
    if lc == "debt_specified":
        return Classification(lc, "ST", "slab (specified)", slab, "slab", days)
    reg = _regime(tr["debt_old_and_other"]["regimes"], sale_day)
    lt = days is not None and days > int(reg["lt_days"])
    if lt:
        r = float(reg["ltcg"])
        return Classification(lc, "LT", _label(reg), r, f"{r:.4g}", days)
    return Classification(lc, "ST", _label(reg), slab, "slab", days)


def classify_lot(lot: Mapping[str, Any], as_on: Any, tc: TaxClass) -> Classification:
    """Classification of a lot's unrealised gain if it were sold on ``as_on``."""
    return classify(lot_class(tc, lot["open_date"]), lot["open_date"], to_date(as_on))


def classify_sale(sale: Mapping[str, Any], tc: TaxClass) -> Classification:
    open_date = sale.get("open_date")
    open_date = None if pd.isna(open_date) else open_date
    return classify(lot_class(tc, open_date), open_date, sale["sale_date"])


def classes_for(model: PortfolioModel, warnings: list[AnalyticsWarning] | None = None
                ) -> dict[str, TaxClass]:  # fmt: skip
    return {str(r["fund_key"]): tax_class(r, warnings) for r in model.holdings.to_dict("records")}


# --------------------------------------------------------------------- the arithmetic
GAIN_COLUMNS = ["fund_key", "lot_id", "open_date", "sale_date", "units", "cost", "proceeds",
                "gain", "lot_class", "term", "regime", "rate", "rate_label", "holding_days"]  # fmt: skip
BUCKET_COLUMNS = ["lot_class", "term", "regime", "rate", "rate_label", "net_gain", "exemption",
                  "taxable", "tax"]  # fmt: skip


def exemption_for(fy: str) -> float:
    return float(rules()["equity"]["ltcg_exemption_by_fy"].get(str(fy), 0.0))


def tax_buckets(gains: pd.DataFrame, exemption: float) -> pd.DataFrame:
    """Net each (class, term, regime, rate) bucket, apply the equity LTCG exemption to the
    highest-rate equity LT buckets first, then tax incl. cess. Negative buckets pay nothing."""
    cess = float(rules()["cess"])
    if gains.empty:
        return pd.DataFrame(columns=BUCKET_COLUMNS)
    grp = gains.groupby(["lot_class", "term", "regime", "rate", "rate_label"], sort=True,
                        dropna=False)["gain"].sum().reset_index(name="net_gain")  # fmt: skip
    grp["exemption"] = 0.0
    left = float(exemption)
    eq_lt = grp[(grp["lot_class"] == "equity") & (grp["term"] == "LT") & (grp["net_gain"] > 0)]
    for i in eq_lt.sort_values("rate", ascending=False, kind="stable").index:
        use = min(left, float(grp.at[i, "net_gain"]))
        grp.at[i, "exemption"] = use
        left -= use
    grp["taxable"] = (grp["net_gain"] - grp["exemption"]).clip(lower=0.0)
    grp["tax"] = grp["taxable"] * grp["rate"] * (1.0 + cess)
    return grp[BUCKET_COLUMNS]


def _warn_rows(rows: pd.DataFrame, warnings: list[AnalyticsWarning]) -> None:
    tr = rules()
    gf = to_date(tr["equity"]["grandfather_date"])
    seen: set[tuple[str, str]] = set()
    for r in rows.to_dict("records"):
        key = str(r["fund_key"])
        od = r["open_date"]
        if (r["lot_class"] == "equity" and r["term"] == "LT" and pd.notna(od)
                and od < gf and (key, "gf") not in seen):  # fmt: skip
            seen.add((key, "gf"))
            warnings.append(
                awarn(
                    "GRANDFATHERING_NOT_MODELLED",
                    key,
                    f"Equity units bought before {gf.isoformat()}: the "
                    "31-Jan-2018 grandfathered cost is not modelled.",
                )
            )
        if (r["lot_class"] == "debt_old_and_other" and r["term"] == "LT"
                and r["regime"].endswith("2024-07-22") and (key, "ix") not in seen):  # fmt: skip
            seen.add((key, "ix"))
            warnings.append(
                awarn(
                    "INDEXATION_NOT_MODELLED",
                    key,
                    "Long-term debt gain under the pre-23-Jul-2024 regime: "
                    "indexation is not modelled (the estimate is high).",
                )
            )
        if r["rate_label"] == "slab" and ("*", "slab") not in seen:
            seen.add(("*", "slab"))
            warnings.append(
                awarn(
                    "SLAB_RATE_ASSUMED",
                    None,
                    f"Slab-rate gains use the configured slab rate "
                    f"{float(tr['slab_rate']):.0%} (edit tax_rules.yaml).",
                )
            )


def _with_class(rows: list[dict[str, Any]], classes: Mapping[str, TaxClass], as_on: Any = None
                ) -> pd.DataFrame:  # fmt: skip
    out = []
    for r in rows:
        tc = classes.get(str(r["fund_key"]), TaxClass("other", known=False))
        c = classify_sale(r, tc) if as_on is None else classify_lot(r, as_on, tc)
        out.append(
            {
                **r,
                "lot_class": c.lot_class,
                "term": c.term,
                "regime": c.regime,
                "rate": c.rate,
                "rate_label": c.rate_label,
                "holding_days": c.holding_days,
            }
        )
    return pd.DataFrame(out, columns=GAIN_COLUMNS)


# ------------------------------------------------------------------------ realised
def realised_gains(sales: pd.DataFrame, classes: Mapping[str, TaxClass], fy: str) -> pd.DataFrame:
    """Sales dated in FY ``fy`` (1 Apr - 31 Mar), classified (:data:`GAIN_COLUMNS`)."""
    start, end = fy_bounds(fy)
    part = sales[(sales["sale_date"] >= start) & (sales["sale_date"] <= end)]
    rows = [{"fund_key": s["fund_key"], "lot_id": s["lot_id"], "open_date": s["open_date"],
             "sale_date": s["sale_date"], "units": float(s["units"]), "cost": float(s["cost"]),
             "proceeds": float(s["proceeds"]), "gain": float(s["gain"])}
            for s in part.to_dict("records")]  # fmt: skip
    return _with_class(rows, classes)


def realised_tax(model: PortfolioModel, fy: str = "2024-25",
                 classes: Mapping[str, TaxClass] | None = None) -> dict[str, Any]:  # fmt: skip
    """The estimated tax on sales in FY ``fy``: rows, buckets, stcg, ltcg, exemption,
    exemption_used, est_tax, notes, warnings, is_estimate, rules_version."""
    warnings: list[AnalyticsWarning] = []
    classes = dict(classes) if classes is not None else classes_for(model, warnings)
    rows = realised_gains(model.sales_df, classes, fy)
    exemption = exemption_for(fy)
    buckets = tax_buckets(rows, exemption)
    _warn_rows(rows, warnings)
    return {
        "fy": fy, "rows": rows, "buckets": buckets,
        "stcg": float(rows.loc[rows["term"] == "ST", "gain"].sum()),
        "ltcg": float(rows.loc[rows["term"] == "LT", "gain"].sum()),
        "equity_ltcg": _equity_ltcg(rows), "exemption": exemption,
        "exemption_used": float(buckets["exemption"].sum()) if len(buckets) else 0.0,
        "est_tax": float(buckets["tax"].sum()) if len(buckets) else 0.0,
        "notes": list(NOTES), "warnings": warnings, "is_estimate": True,
        "rules_version": rules_version(),
    }  # fmt: skip


def _equity_ltcg(rows: pd.DataFrame) -> float:
    eq = rows[(rows["lot_class"] == "equity") & (rows["term"] == "LT")]
    return float(eq["gain"].sum()) if len(eq) else 0.0


# ---------------------------------------------------------------------- unrealised
def open_lot_values(model: PortfolioModel) -> list[dict[str, Any]]:
    """Open lots of model-valued holdings at the holding's valuation NAV."""
    hold = model.holdings.set_index("fund_key")
    out = []
    for lot in model.lots_df.to_dict("records"):
        units = float(lot["remaining_units"])
        key = lot["fund_key"]
        if units <= 1e-9 or key not in hold.index or hold.at[key, "value_source"] != "model":
            continue
        nav = rate(hold.at[key, "nav_as_on"])
        if nav is None:
            continue
        value = units * nav
        out.append({"fund_key": key, "lot_id": lot["lot_id"], "open_date": lot["open_date"],
                    "sale_date": model.as_on, "units": units, "cost": float(lot["remaining_cost"]),
                    "proceeds": value, "gain": value - float(lot["remaining_cost"])})  # fmt: skip
    return out


def unrealised_tax(model: PortfolioModel, as_on: Any = None,
                   classes: Mapping[str, TaxClass] | None = None) -> dict[str, Any]:  # fmt: skip
    """If everything were sold at as-on: lots, per-fund (st_gain, lt_gain, est_tax before the
    exemption), buckets and est_tax for the portfolio (the FY exemption less the equity LTCG
    already realised in that FY)."""
    day = to_date(as_on) or model.as_on
    warnings: list[AnalyticsWarning] = []
    classes = dict(classes) if classes is not None else classes_for(model, warnings)
    lots = _with_class(open_lot_values(model), classes, as_on=day)
    fy = fy_of(day)
    done = realised_gains(model.sales_df, classes, fy)
    exemption = max(0.0, exemption_for(fy) - max(0.0, _equity_ltcg(done)))
    buckets = tax_buckets(lots, exemption)
    cess = float(rules()["cess"])
    per_fund = []
    for key, grp in lots.groupby("fund_key", sort=False):
        st = float(grp.loc[grp["term"] == "ST", "gain"].sum())
        lt = float(grp.loc[grp["term"] == "LT", "gain"].sum())
        tax = float((grp["gain"].clip(lower=0) * grp["rate"]).sum() * (1 + cess))
        per_fund.append({"fund_key": key, "st_gain": st, "lt_gain": lt,
                         "est_tax_no_exemption": tax})  # fmt: skip
    _warn_rows(lots, warnings)
    return {
        "as_on": day, "lots": lots,
        "per_fund": pd.DataFrame(per_fund, columns=["fund_key", "st_gain", "lt_gain",
                                                    "est_tax_no_exemption"]),
        "buckets": buckets, "st_gain": float(lots.loc[lots["term"] == "ST", "gain"].sum()),
        "lt_gain": float(lots.loc[lots["term"] == "LT", "gain"].sum()),
        "exemption_left": exemption,
        "est_tax": float(buckets["tax"].sum()) if len(buckets) else 0.0,
        "notes": list(NOTES), "warnings": warnings, "is_estimate": True,
        "rules_version": rules_version(),
    }  # fmt: skip


# ------------------------------------------------------------------------- ELSS
def elss_lock_in(model: PortfolioModel, as_on: Any = None,
                 classes: Mapping[str, TaxClass] | None = None) -> pd.DataFrame:  # fmt: skip
    """Per open ELSS lot: unlock_date (open_date + elss_lock_in_days), locked / unlocked units
    and rupees at the valuation NAV."""
    day = to_date(as_on) or model.as_on
    classes = dict(classes) if classes is not None else classes_for(model)
    lock = int(rules()["elss_lock_in_days"])
    cols = ["fund_key", "lot_id", "open_date", "unlock_date", "units", "locked_units",
            "unlocked_units", "locked_value", "unlocked_value"]  # fmt: skip
    rows = []
    for r in open_lot_values(model):
        if not classes.get(str(r["fund_key"]), TaxClass("other")).elss:
            continue
        unlock = r["open_date"] + timedelta(days=lock)
        locked = day < unlock
        nav = r["proceeds"] / r["units"]
        rows.append({"fund_key": r["fund_key"], "lot_id": r["lot_id"], "open_date": r["open_date"],
                     "unlock_date": unlock, "units": r["units"],
                     "locked_units": r["units"] if locked else 0.0,
                     "unlocked_units": 0.0 if locked else r["units"],
                     "locked_value": r["proceeds"] if locked else 0.0,
                     "unlocked_value": 0.0 if locked else r["proceeds"], "nav": nav})  # fmt: skip
    return pd.DataFrame(rows, columns=cols)


# ---------------------------------------------------------------------- harvesting
def harvest_headroom(model: PortfolioModel, fy: str | None = None,
                     classes: Mapping[str, TaxClass] | None = None,
                     warnings: list[AnalyticsWarning] | None = None) -> dict[str, Any]:  # fmt: skip
    """How much long-term equity gain could be realised in FY ``fy`` tax-free (information,
    not advice). headroom = the FY exemption - equity LTCG already realised in the FY (min 0).
    Lots are walked FIFO within each fund (a redemption always sells the oldest units first),
    funds in order of their oldest lot; a fund's walk stops at its first lot that is not
    long-term equity, still in the ELSS lock-in, or under an exit load."""
    from analytics.exitload import parse_exit_load, under_exit_load

    day = model.as_on
    fy = fy or fy_of(day)
    classes = dict(classes) if classes is not None else classes_for(model)
    done = realised_gains(model.sales_df, classes, fy)
    already = max(0.0, _equity_ltcg(done))
    exemption = exemption_for(fy)
    headroom = max(0.0, exemption - already)
    lock = int(rules()["elss_lock_in_days"])
    hold = model.holdings.set_index("fund_key")
    lots = pd.DataFrame(open_lot_values(model))
    left = headroom
    picked = []
    if len(lots):
        order = lots.groupby("fund_key")["open_date"].min().sort_values(kind="stable").index
        for key in order:
            tc = classes.get(str(key), TaxClass("other"))
            if tc.tax_class != "equity" or left <= 0.005:
                continue
            rule = parse_exit_load(hold.at[key, "exit_load_text"], warnings, key)
            units = gain = 0.0
            for lot in lots[lots["fund_key"] == key].sort_values(["open_date", "lot_id"],
                                                                 kind="stable").to_dict("records"):  # fmt: skip
                c = classify("equity", lot["open_date"], day)
                locked = tc.elss and day < lot["open_date"] + timedelta(days=lock)
                if c.term != "LT" or locked or under_exit_load(rule, lot["open_date"], day):
                    break
                per_unit = lot["gain"] / lot["units"]
                if per_unit <= 0:
                    take = lot["units"]
                else:
                    take = min(lot["units"], math.floor(left / per_unit * 1000) / 1000)
                units += take
                gain += take * per_unit
                left -= take * per_unit
                if take < lot["units"] or left <= 0.005:
                    break
            if units > 0:
                nav = rate(hold.at[key, "nav_as_on"]) or 0.0
                picked.append({"fund_key": key, "units": round(units, 3), "amount": units * nav,
                               "gain": gain})  # fmt: skip
    rows = pd.DataFrame(picked, columns=["fund_key", "units", "amount", "gain"])
    return {"fy": fy, "exemption": exemption, "realised_equity_ltcg": already,
            "headroom": headroom, "rows": rows,
            "gain_realised": float(rows["gain"].sum()) if len(rows) else 0.0,
            "label": ADVICE_LABEL, "is_estimate": True, "rules_version": rules_version()}  # fmt: skip
