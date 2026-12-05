"""Training data assembly, walk-forward evaluation, candidate fitting (pure functions, no I/O side effects)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .features import FEATURES, build_table, rolling_base_rate
from .model import NvdaModel, scores
from .policy import FROZEN_POLICY


def assemble_table(dev_bars: pd.DataFrame | None, api_bars: pd.DataFrame | None = None) -> pd.DataFrame:
    """Labeled feature table from the dev CSV and (in replay) the API's clean history.

    Each source is featurized on its own, so no return/rolling window crosses the seam between the two
    (their price basis may differ). For dates covered by the API, the API rows win and dev rows are dropped.
    """
    parts = []
    if api_bars is not None and len(api_bars):
        first_api = api_bars["date"].min()
        if dev_bars is not None and len(dev_bars):
            dev_bars = dev_bars[dev_bars["date"] < first_api]
    for name, bars in (("dev", dev_bars), ("api", api_bars)):
        if bars is None or len(bars) < 2:
            continue
        t = build_table(bars, source=name)
        t["base"] = rolling_base_rate(t["label"], FROZEN_POLICY.baseline_window,
                                      FROZEN_POLICY.prob_clip_lo, FROZEN_POLICY.prob_clip_hi).values
        parts.append(t)
    if not parts:
        return pd.DataFrame(columns=["date", *FEATURES, "label", "target_date", "source", "base"])
    return pd.concat(parts, ignore_index=True)


def labeled(table: pd.DataFrame) -> pd.DataFrame:
    t = table.dropna(subset=["label", "target_date"])
    return t.dropna(subset=FEATURES)


def recency_weights(n: int, halflife: float | None) -> np.ndarray | None:
    """Exponential recency weights (newest row = 1), normalised to mean 1. None = unweighted."""
    if not halflife or n == 0:
        return None
    w = 0.5 ** (np.arange(n - 1, -1, -1) / float(halflife))
    return w / w.mean()


def fit_candidate(train: pd.DataFrame, kind: str, params: dict, lam: float,
                  halflife: float | None = None) -> NvdaModel:
    m = NvdaModel(kind=kind, params=params, lam=lam,
                  clip_lo=FROZEN_POLICY.prob_clip_lo, clip_hi=FROZEN_POLICY.prob_clip_hi)
    train = train.sort_values("date")
    m.fit(train, train["label"].to_numpy(), sample_weight=recency_weights(len(train), halflife))
    if halflife:
        m.meta["recency_halflife_rows"] = halflife
    m.meta["trained_through"] = str(train["target_date"].max())
    m.meta["train_rows"] = int(len(train))
    m.meta["train_first_date"] = str(train["date"].min())
    return m


CANDIDATES = {
    "lr_c0.01": ("lr", {"C": 0.01}),
    "lr_c0.1": ("lr", {"C": 0.1}),
    "lr_c1": ("lr", {"C": 1.0}),
    "hgb_d2": ("hgb", {"max_depth": 2, "max_iter": 100, "learning_rate": 0.05}),
}
LAMBDAS = (0.0, 0.25, 0.5, 0.75, 1.0)


def quarter_starts(first: str, last: str) -> list[str]:
    d = dt.date.fromisoformat(first)
    end = dt.date.fromisoformat(last)
    out = []
    while d <= end:
        out.append(d.isoformat())
        m = d.month + 3
        d = dt.date(d.year + (m - 1) // 12, (m - 1) % 12 + 1, 1)
    return out


@dataclass
class WalkForwardResult:
    predictions: pd.DataFrame   # date, fold, label, base, candidate raw probs
    folds: list[dict]


def walk_forward(table: pd.DataFrame, first_fold: str, last_date: str) -> WalkForwardResult:
    """Expanding-window walk-forward: fold k trains on rows whose TARGET date is before the fold start."""
    lab = labeled(table)
    starts = quarter_starts(first_fold, last_date)
    rows, folds = [], []
    for i, start in enumerate(starts):
        stop = starts[i + 1] if i + 1 < len(starts) else "9999-12-31"
        train = lab[lab["target_date"] < start]
        test = lab[(lab["date"] >= start) & (lab["date"] < stop)]
        if len(test) == 0 or len(train) < 200:
            continue
        assert train["target_date"].max() < test["date"].min()
        out = test[["date", "label", "base"]].copy()
        out["fold"] = start
        for name, (kind, params) in CANDIDATES.items():
            m = fit_candidate(train, kind, params, lam=1.0)
            out[name] = m.raw_proba(test)
        rows.append(out)
        folds.append({"fold_start": start, "train_rows": int(len(train)), "test_rows": int(len(test)),
                      "train_cutoff": str(train["target_date"].max())})
    return WalkForwardResult(pd.concat(rows, ignore_index=True), folds)


def shrink(raw: np.ndarray, base: np.ndarray, lam: float) -> np.ndarray:
    p = base + lam * (raw - base)
    return np.clip(p, FROZEN_POLICY.prob_clip_lo, FROZEN_POLICY.prob_clip_hi)


def evaluate_grid(pred: pd.DataFrame) -> dict:
    out = {"baseline": scores(pred["base"], pred["label"], pred["base"])}
    for name in CANDIDATES:
        for lam in LAMBDAS:
            p = shrink(pred[name].to_numpy(), pred["base"].to_numpy(), lam)
            out[f"{name}@{lam}"] = scores(p, pred["label"], pred["base"])
    return out


def paired_bootstrap_se(pred: pd.DataFrame, name: str, lam: float, n_boot: int = 2000, seed: int = 7) -> dict:
    """Bootstrap the Brier difference (model - baseline) over test days."""
    p = shrink(pred[name].to_numpy(), pred["base"].to_numpy(), lam)
    y, b = pred["label"].to_numpy(), pred["base"].to_numpy()
    d = (p - y) ** 2 - (b - y) ** 2
    rng = np.random.default_rng(seed)
    boots = np.array([d[rng.integers(0, len(d), len(d))].mean() for _ in range(n_boot)])
    return {"mean_diff": float(d.mean()), "se": float(boots.std()),
            "ci95": [float(np.quantile(boots, 0.025)), float(np.quantile(boots, 0.975))]}
