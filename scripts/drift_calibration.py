"""Measure false-alarm rate and detection power of the frozen drift thresholds on the NVDA dev history.

False alarms: every day t of the real series (no injected change). Power: the last 30 bars of a window are
replaced by a shifted version (volatility x2.5, mean +0.6%/day, volume x3, prices x0.25 i.e. a pure re-scaling).
Writes evidence/ml/drift_calibration.json.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from nvda_agent.data import load_csv  # noqa: E402
from nvda_agent.drift import data_drift  # noqa: E402
from nvda_agent.policy import FROZEN_POLICY as P  # noqa: E402


def shifted(bars, kind, rng):
    b = bars.copy().reset_index(drop=True)
    W = P.drift_recent_window
    idx = np.arange(len(b) - W, len(b))
    logc = np.log(b["close"].to_numpy(float))
    r = np.diff(logc, prepend=logc[0])
    if kind == "volatility_x2.5":
        r[idx] = r[idx] * 2.5
    elif kind == "mean_+0.6pct":
        r[idx] = r[idx] + 0.006
    if kind in ("volatility_x2.5", "mean_+0.6pct"):
        newc = np.exp(np.cumsum(r) - r[0] + logc[0])
        scale = newc / b["close"].to_numpy(float)
        for k in ("open", "high", "low", "close"):
            b[k] = b[k] * scale
    if kind == "volume_x3":
        b.loc[idx, "volume"] = (b.loc[idx, "volume"] * 3).astype(int)
    if kind == "price_scale_x0.25_all":
        for k in ("open", "high", "low", "close"):
            b[k] = b[k] * 0.25
    return b


def main():
    bars = load_csv(str(ROOT / "data/nvda.csv")).valid
    need = P.drift_recent_window + P.drift_reference_window + 1
    ends = list(range(need, len(bars) + 1))
    null = [data_drift(bars.iloc[:e], P) for e in ends]
    fa = {"any": float(np.mean([d["detected"] for d in null]))}
    for trig in ("return_distribution", "volatility", "return_mean", "volume"):
        fa[trig] = float(np.mean([trig in d["triggers"] for d in null]))
    rng = np.random.default_rng(1)
    sample_ends = rng.choice(ends, size=min(150, len(ends)), replace=False)
    power = {}
    for kind in ("volatility_x2.5", "mean_+0.6pct", "volume_x3", "price_scale_x0.25_all"):
        det = [data_drift(shifted(bars.iloc[:e], kind, rng), P)["detected"] for e in sample_ends]
        power[kind] = float(np.mean(det))
    out = {"windows_evaluated": len(null), "policy": P.as_dict(),
           "false_alarm_rate_per_day_on_real_history": fa,
           "detection_rate_on_injected_shifts": power,
           "note": "daily windows overlap, so false alarms cluster in real regime changes (e.g. 2016-2017)"}
    path = ROOT / "evidence/ml/drift_calibration.json"
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("false_alarm_rate_per_day_on_real_history",
                                          "detection_rate_on_injected_shifts")}, indent=1))


if __name__ == "__main__":
    main()
