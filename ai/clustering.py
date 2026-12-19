"""Fund clustering (L6): pure scikit-learn, no LLM, always available.

Features: the ``cluster.features`` columns of the L5 ``fund_metrics`` (active funds whose risk
metrics were computed, ``risk_flag == "ok"``; others are excluded and listed). Missing values
take the column median (noted); a column with no values at all is dropped (noted). Features
are z-scored; k-means with k from 2 to ``max_clusters`` (at most n - 1), k chosen by the best
silhouette, fixed ``random_seed``. Labels describe each cluster's median return and
volatility against the overall median ("higher-vol, higher-return group"); no invented names.
The correlation matrix (daily NAV returns over the common window of the risk period) gives
the dendrogram: average linkage on 1 - correlation.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from ai.common import ai_settings
from analytics.common import as_series
from analytics.common import settings as l5_settings

DESCRIBE = {"xirr": "return", "volatility": "vol", "max_drawdown": "drawdown",
            "sharpe": "sharpe", "beta": "beta"}  # fmt: skip


@dataclass(frozen=True)
class ClusterResult:
    labels: dict[str, str]  # fund_key -> cluster label
    n_clusters: int
    silhouette: float | None
    features_used: list[str]
    pca_2d: pd.DataFrame = field(default_factory=pd.DataFrame)  # fund_key, x, y, cluster
    linkage_matrix: np.ndarray | None = None
    correlation_matrix: pd.DataFrame = field(default_factory=pd.DataFrame)
    notes: list[str] = field(default_factory=list)
    excluded: dict[str, str] = field(default_factory=dict)  # fund_key -> reason
    medians: pd.DataFrame = field(default_factory=pd.DataFrame)  # per cluster label


def _eligible(fm: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, str]]:
    excluded: dict[str, str] = {}
    keep = []
    for r in fm.to_dict("records"):
        if r.get("status") != "ACTIVE":
            continue
        flag = r.get("risk_flag")
        if flag != "ok":
            excluded[r["fund_key"]] = f"risk metrics not computed ({flag or 'no NAV history'})"
            continue
        keep.append(r["fund_key"])
    return fm[fm["fund_key"].isin(keep)].reset_index(drop=True), excluded


def _matrix(df: pd.DataFrame, features: list[str], notes: list[str]
            ) -> tuple[np.ndarray, list[str]]:  # fmt: skip
    cols = []
    data = {}
    for f in features:
        if f not in df.columns:
            notes.append(f"feature {f} is not in fund_metrics; dropped")
            continue
        s = pd.to_numeric(pd.Series(list(df[f]), dtype=object), errors="coerce").astype(float)
        if s.notna().sum() == 0:
            notes.append(f"feature {f} has no values; dropped")
            continue
        missing = int(s.isna().sum())
        if missing:
            notes.append(f"feature {f}: {missing} missing value(s) replaced by the median")
            s = s.fillna(s.median())
        if float(s.std(ddof=0)) < 1e-12:
            notes.append(f"feature {f} is constant; dropped")
            continue
        cols.append(f)
        data[f] = s.to_numpy(float)
    if not cols:
        return np.empty((len(df), 0)), cols
    x = np.column_stack([data[c] for c in cols])
    return (x - x.mean(axis=0)) / x.std(axis=0), cols


def _label(med: pd.Series, overall: pd.Series) -> str:
    parts = []
    for f, word in (("volatility", "vol"), ("xirr", "return")):
        if f in med.index and f in overall.index:
            parts.append(f"{'higher' if med[f] >= overall[f] else 'lower'}-{word}")
    if not parts:
        f = med.index[0]
        parts.append(f"{'higher' if med[f] >= overall[f] else 'lower'}-{DESCRIBE.get(f, f)}")
    return ", ".join(parts) + " group"


def correlation_matrix(histories: Mapping[str, Any], keys: list[str], as_on: Any = None,
                       years: int | None = None) -> pd.DataFrame:  # fmt: skip
    """Daily-return correlation of the funds' NAVs over their common window."""
    years = years or int(l5_settings()["analytics"]["risk_window_years"])
    rets = {}
    for k in keys:
        s = as_series(histories.get(k))
        if len(s) < 3:
            continue
        end = pd.Timestamp(as_on) if as_on is not None else s.index[-1]
        s = s[(s.index > end - pd.DateOffset(years=years)) & (s.index <= end)]
        rets[k] = s.pct_change().dropna()
    if len(rets) < 2:
        return pd.DataFrame()
    df = pd.concat(rets, axis=1, join="inner").dropna()
    if len(df) < 3:
        return pd.DataFrame()
    return df.corr().fillna(0.0)


def _linkage(corr: pd.DataFrame) -> np.ndarray | None:
    from scipy.cluster.hierarchy import linkage
    from scipy.spatial.distance import squareform

    if corr.shape[0] < 2:
        return None
    dist = (1.0 - corr.to_numpy(float)).clip(min=0.0)
    np.fill_diagonal(dist, 0.0)
    dist = (dist + dist.T) / 2.0
    return linkage(squareform(dist, checks=False), method="average")


def cluster_funds(res: Any, cfg: Mapping[str, Any] | None = None) -> ClusterResult:
    """Cluster the funds of an AnalyticsResult (anything with ``fund_metrics``; optional
    ``histories`` and ``as_on``). Never raises for too few funds."""
    from sklearn.cluster import KMeans
    from sklearn.decomposition import PCA
    from sklearn.metrics import silhouette_score

    c = ai_settings(cfg)["cluster"]
    notes: list[str] = []
    fm, excluded = _eligible(res.fund_metrics)
    keys = list(fm["fund_key"])
    histories = getattr(res, "histories", None) or {}
    corr = correlation_matrix(histories, keys, getattr(res, "as_on", None)) if histories else (
        pd.DataFrame())  # fmt: skip
    link = _linkage(corr) if len(corr) else None
    if len(fm) < int(c["min_funds"]):
        notes.append(f"{len(fm)} fund(s) with risk metrics; clustering needs {c['min_funds']}")
        return ClusterResult({}, 0, None, [], notes=notes, excluded=excluded,
                             correlation_matrix=corr, linkage_matrix=link)  # fmt: skip
    x, used = _matrix(fm, list(c["features"]), notes)
    if not used:
        notes.append("no usable features")
        return ClusterResult({}, 0, None, [], notes=notes, excluded=excluded,
                             correlation_matrix=corr, linkage_matrix=link)  # fmt: skip
    seed = int(c["random_seed"])
    best: tuple[float, int, np.ndarray] | None = None
    for k in range(2, min(int(c["max_clusters"]), len(fm) - 1) + 1):
        lab = KMeans(n_clusters=k, n_init=10, random_state=seed).fit_predict(x)
        if len(set(lab)) < 2:
            continue
        score = float(silhouette_score(x, lab))
        if best is None or score > best[0] + 1e-12:
            best = (score, k, lab)
    if best is None:
        notes.append("all funds fall in one group")
        lab, score, k = np.zeros(len(fm), dtype=int), None, 1
    else:
        score, k, lab = best
    raw = fm[used].apply(lambda s: pd.to_numeric(pd.Series(list(s), dtype=object),
                                                 errors="coerce").astype(float).to_numpy())  # fmt: skip
    raw = raw.fillna(raw.median())
    overall = raw.median()
    names = {}
    medians = []
    for cl in sorted(set(lab)):
        med = raw[lab == cl].median()
        names[cl] = _label(med, overall)
        medians.append({"cluster": cl, "n_funds": int((lab == cl).sum()), **med.to_dict()})
    counts: dict[str, int] = {}
    for cl in sorted(names):
        counts[names[cl]] = counts.get(names[cl], 0) + 1
    seen: dict[str, int] = {}
    for cl in sorted(names):
        base = names[cl]
        if counts[base] > 1:
            seen[base] = seen.get(base, 0) + 1
            names[cl] = f"{base} {chr(64 + seen[base])}"
    med_df = pd.DataFrame(medians)
    med_df.insert(0, "label", [names[c_] for c_ in med_df["cluster"]])
    pca = PCA(n_components=min(2, x.shape[1]), random_state=seed).fit_transform(x)
    pca_df = pd.DataFrame({"fund_key": keys, "x": pca[:, 0],
                           "y": pca[:, 1] if pca.shape[1] > 1 else 0.0,
                           "cluster": [names[c_] for c_ in lab]})  # fmt: skip
    return ClusterResult(labels={k_: names[c_] for k_, c_ in zip(keys, lab, strict=True)},
                         n_clusters=int(k), silhouette=score, features_used=used, pca_2d=pca_df,
                         linkage_matrix=link, correlation_matrix=corr, notes=notes,
                         excluded=excluded, medians=med_df)  # fmt: skip
