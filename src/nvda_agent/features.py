"""Scale-free features and labels. Every feature at row t uses only rows <= t of the same contiguous source."""
from __future__ import annotations

import numpy as np
import pandas as pd

FEATURES = [
    "ret_1", "ret_2", "ret_3", "ret_5", "ret_10", "ret_20", "ret_lag1",
    "vol_5", "vol_10", "vol_20", "vol_ratio",
    "hl_range", "co", "clv", "gap",
    "vlm_z", "vlm_ratio5",
    "ma10", "ma20", "ma50",
    "dow_0", "dow_1", "dow_2", "dow_3", "dow_4",
]
WARMUP_ROWS = 60  # rows needed before every feature is defined (ma50 + returns)


def make_features(bars: pd.DataFrame) -> pd.DataFrame:
    """bars: validated frame with unique ascending dates. Returns a frame indexed like bars."""
    df = bars.reset_index(drop=True)
    c, o, h, low = (df[k].astype(float) for k in ("close", "open", "high", "low"))
    logc = np.log(c)
    r = logc.diff()
    out = pd.DataFrame(index=df.index)
    for k in (1, 2, 3, 5, 10, 20):
        out[f"ret_{k}"] = logc - logc.shift(k)
    out["ret_lag1"] = r.shift(1)
    for k in (5, 10, 20):
        out[f"vol_{k}"] = r.rolling(k, min_periods=k).std()
    out["vol_ratio"] = out["vol_5"] / out["vol_20"]
    out["hl_range"] = np.log(h / low)
    out["co"] = np.log(c / o)
    rng = (h - low).replace(0, np.nan)
    out["clv"] = ((c - low) / rng).fillna(0.5)
    out["gap"] = np.log(o / c.shift(1))
    lv = np.log1p(df["volume"].astype(float))
    m20, s20 = lv.rolling(20, min_periods=20).mean(), lv.rolling(20, min_periods=20).std()
    out["vlm_z"] = (lv - m20) / s20.replace(0, np.nan)
    out["vlm_ratio5"] = lv.rolling(5, min_periods=5).mean() - m20
    for k in (10, 20, 50):
        out[f"ma{k}"] = logc - np.log(c.rolling(k, min_periods=k).mean())
    dow = pd.to_datetime(df["date"]).dt.day_of_week
    for d in range(5):
        out[f"dow_{d}"] = (dow == d).astype(float)
    out = out.replace([np.inf, -np.inf], np.nan)
    out.insert(0, "date", df["date"].values)
    return out


def make_labels(bars: pd.DataFrame) -> pd.DataFrame:
    """label_t = 1 if close_{t+1} > close_t else 0 (ties DOWN); target_date = date_{t+1}; last row unlabeled."""
    df = bars.reset_index(drop=True)
    nxt = df["close"].shift(-1)
    label = (nxt > df["close"]).astype(float)
    label[nxt.isna()] = np.nan
    return pd.DataFrame({"date": df["date"].values, "label": label.values,
                         "target_date": df["date"].shift(-1).values})


def build_table(bars: pd.DataFrame, source: str = "dev") -> pd.DataFrame:
    """Features + labels for one contiguous source (never across sources)."""
    f = make_features(bars)
    lab = make_labels(bars)
    f["label"] = lab["label"].values
    f["target_date"] = lab["target_date"].values
    f["source"] = source
    return f


def rolling_base_rate(labels: pd.Series, window: int = 60, lo: float = 0.05, hi: float = 0.95) -> pd.Series:
    """Causal base rate for row t: UP fraction of up to `window` labeled transitions visible at t.

    At the close of t, the transition (t-1 -> t) is the latest visible label, i.e. labels of rows <= t-1.
    With no visible labels the prior is 0.5.
    """
    visible = labels.shift(1)
    rate = visible.rolling(window, min_periods=1).mean().fillna(0.5)
    return rate.clip(lo, hi)


def base_rate_now(closes: list[float] | np.ndarray, window: int = 60, lo: float = 0.05, hi: float = 0.95) -> float:
    """Base rate at the latest row from a close series (all transitions inside the series are visible)."""
    c = np.asarray(closes, dtype=float)
    if len(c) < 2:
        return 0.5
    ups = (c[1:] > c[:-1]).astype(float)[-window:]
    return float(np.clip(ups.mean(), lo, hi))
