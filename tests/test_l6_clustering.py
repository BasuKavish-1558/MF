"""L6 clustering: deterministic, recovers known groups, never raises, valid dendrogram."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import is_valid_linkage
from sklearn.metrics import adjusted_rand_score

from ai.clustering import ClusterResult, cluster_funds, correlation_matrix


def _metrics(rows: list[dict]) -> SimpleNamespace:
    df = pd.DataFrame(rows)
    df["status"] = "ACTIVE"
    df["risk_flag"] = df.get("risk_flag", "ok")
    for c in ("xirr", "volatility", "max_drawdown", "sharpe", "beta"):
        df[c] = pd.Series([None if pd.isna(v) else float(v) for v in df[c]], dtype=object)
    return SimpleNamespace(fund_metrics=df)


def _groups(seed: int = 0):
    rng = np.random.default_rng(seed)
    centres = [(0.05, 0.08, 0.10, 0.3, 0.7), (0.12, 0.15, 0.20, 0.8, 1.0),
               (0.20, 0.25, 0.35, 0.7, 1.3)]  # fmt: skip
    rows, truth = [], []
    for g, c in enumerate(centres):
        for i in range(8):
            v = np.array(c) * (1 + rng.normal(0, 0.03, 5))
            rows.append(
                {
                    "fund_key": f"g{g}_{i}",
                    "xirr": v[0],
                    "volatility": v[1],
                    "max_drawdown": v[2],
                    "sharpe": v[3],
                    "beta": v[4],
                }
            )
            truth.append(g)
    return rows, truth


def test_known_groups_are_recovered() -> None:
    rows, truth = _groups()
    cr = cluster_funds(_metrics(rows))
    assert cr.n_clusters == 3 and cr.silhouette > 0.5
    pred = [cr.labels[r["fund_key"]] for r in rows]
    ari = adjusted_rand_score(truth, pred)
    assert ari >= 0.9, ari
    assert all(label and " group" in label for label in cr.labels.values())
    assert len(set(cr.labels.values())) == 3
    assert len(cr.pca_2d) == 24 and list(cr.medians["n_funds"]) == [8, 8, 8]


def test_deterministic_with_the_same_seed() -> None:
    rows, _ = _groups(1)
    a, b = cluster_funds(_metrics(rows)), cluster_funds(_metrics(rows))
    assert a.labels == b.labels and a.silhouette == b.silhouette
    pd.testing.assert_frame_equal(a.pca_2d, b.pca_2d)


def test_too_few_funds_gives_empty_labels() -> None:
    rows, _ = _groups()
    cr = cluster_funds(_metrics(rows[:3]))
    assert isinstance(cr, ClusterResult) and cr.labels == {} and cr.n_clusters == 0
    assert "clustering needs 4" in cr.notes[0]


def test_missing_values_are_imputed_and_noted() -> None:
    rows, _ = _groups()
    rows[0]["beta"] = None
    rows[5]["sharpe"] = None
    for r in rows:
        r["max_drawdown"] = None  # a whole column missing: dropped
    cr = cluster_funds(_metrics(rows))
    joined = " | ".join(cr.notes)
    assert "beta: 1 missing value(s) replaced by the median" in joined
    assert "sharpe: 1 missing" in joined and "max_drawdown has no values; dropped" in joined
    assert "max_drawdown" not in cr.features_used and len(cr.labels) == 24


def test_excluded_funds_are_listed() -> None:
    rows, _ = _groups()
    m = _metrics(rows)
    m.fund_metrics.loc[0, "risk_flag"] = "insufficient_history"
    cr = cluster_funds(m)
    assert "g0_0" in cr.excluded and "g0_0" not in cr.labels and len(cr.labels) == 23


def test_constant_features_leave_no_usable_columns() -> None:
    rows = [
        {
            "fund_key": f"f{i}",
            "xirr": 0.1,
            "volatility": 0.1,
            "max_drawdown": 0.1,
            "sharpe": 1.0,
            "beta": 1.0,
        }
        for i in range(6)
    ]
    cr = cluster_funds(_metrics(rows))
    assert cr.labels == {} and "no usable features" in cr.notes


def test_fixture_clusters_and_dendrogram(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    cr = cluster_funds(res)
    active = res.fund_metrics[res.fund_metrics["status"] == "ACTIVE"]["fund_key"]
    assert set(cr.labels) | set(cr.excluded) == set(active)
    assert cr.n_clusters >= 2 and cr.silhouette is not None
    assert is_valid_linkage(cr.linkage_matrix)
    corr = cr.correlation_matrix
    assert corr.shape[0] == corr.shape[1] >= 4 and np.allclose(np.diag(corr), 1.0)
    assert cluster_funds(res).labels == cr.labels


def test_correlation_matrix_needs_two_series() -> None:
    assert correlation_matrix({}, ["a"]).empty
    s = pd.DataFrame({"date": pd.date_range("2024-01-01", periods=2), "nav": [1.0, 1.1]})
    assert correlation_matrix({"a": s, "b": s}, ["a", "b"]).empty
