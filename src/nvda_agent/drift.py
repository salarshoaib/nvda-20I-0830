"""Data drift and performance (bias) drift detection with frozen thresholds (see policy.py, DECISIONS.md D4).

All statistics are level-invariant: they use log returns and log-volume differences, so a pure re-scaling of
prices (different adjustment basis) does not raise drift.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy import stats

from .policy import Policy


def _mad(x) -> float:
    x = np.asarray(x, float)
    return float(np.median(np.abs(x - np.median(x)))) * 1.4826


def data_drift(bars: pd.DataFrame, policy: Policy) -> dict:
    """bars: validated, unique ascending dates, one contiguous source (the replay snapshot/history)."""
    c = bars["close"].to_numpy(dtype=float)
    v = np.log1p(bars["volume"].to_numpy(dtype=float))
    r = np.diff(np.log(c))
    W, R = policy.drift_recent_window, policy.drift_reference_window
    recent, ref = r[-W:], r[-(W + R):-W] if len(r) > W else r[:0]
    vol_recent, vol_ref = v[-W:], v[-(W + R):-W] if len(v) > W else v[:0]
    out = {"window_recent": int(len(recent)), "window_reference": int(len(ref)),
           "last_date": str(bars["date"].iloc[-1]) if len(bars) else None,
           "thresholds": {"ks_return_p": policy.drift_ks_return_p, "vol_ratio_hi": policy.drift_vol_ratio_hi,
                          "vol_ratio_lo": policy.drift_vol_ratio_lo, "mean_z": policy.drift_mean_z,
                          "volume_z": policy.drift_volume_z, "min_samples": policy.drift_min_samples,
                          "min_reference": policy.drift_min_reference}}
    if len(recent) < policy.drift_min_samples or len(ref) < policy.drift_min_reference:
        out.update({"evaluated": False, "detected": False, "reason": "insufficient_samples", "triggers": []})
        return out
    ks = stats.ks_2samp(recent, ref)
    ref_std = float(np.std(ref, ddof=1)) or 1e-12
    # robust scale ratio (MAD): one genuine earnings jump in the window does not look like a regime change
    vol_ratio = _mad(recent) / (_mad(ref) or 1e-12)
    std_ratio = float(np.std(recent, ddof=1)) / ref_std
    mean_z = float(np.mean(recent)) / (ref_std / np.sqrt(len(recent)))
    mad = float(np.median(np.abs(vol_ref - np.median(vol_ref)))) * 1.4826 or 1e-12
    volume_z = (float(np.median(vol_recent)) - float(np.median(vol_ref))) / mad
    triggers = []
    if ks.pvalue < policy.drift_ks_return_p:
        triggers.append("return_distribution")
    if vol_ratio > policy.drift_vol_ratio_hi or vol_ratio < policy.drift_vol_ratio_lo:
        triggers.append("volatility")
    if abs(mean_z) > policy.drift_mean_z:
        triggers.append("return_mean")
    if abs(volume_z) > policy.drift_volume_z:
        triggers.append("volume")
    out.update({"evaluated": True, "ks_stat": float(ks.statistic), "ks_p": float(ks.pvalue),
                "vol_ratio": vol_ratio, "std_ratio": std_ratio, "mean_z": mean_z, "volume_z": volume_z,
                "triggers": triggers, "detected": bool(triggers),
                "unsafe": vol_ratio > policy.drift_unsafe_vol_ratio})
    return out


def performance_drift(matured: list[dict], policy: Policy) -> dict:
    """matured: [{"p": prob, "base": baseline prob, "y": 0/1}] oldest first (labels already observed)."""
    window = matured[-policy.perf_window:]
    out = {"matured": len(matured), "window": len(window), "min_matured": policy.perf_min_matured,
           "threshold_brier_excess": policy.perf_brier_excess}
    if len(window) < policy.perf_min_matured:
        out.update({"evaluated": False, "detected": False})
        return out
    p = np.array([m["p"] for m in window], float)
    b = np.array([m["base"] for m in window], float)
    y = np.array([m["y"] for m in window], float)
    mb, bb = float(np.mean((p - y) ** 2)), float(np.mean((b - y) ** 2))
    out.update({"evaluated": True, "model_brier": mb, "baseline_brier": bb, "excess": mb - bb,
                "accuracy": float(np.mean((p > 0.5) == (y == 1))),
                "detected": (mb - bb) > policy.perf_brier_excess})
    return out
