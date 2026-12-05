"""Create the CHANGED DVC snapshot: the real NVDA dev rows followed by a SYNTHETIC regime-shifted extension.

The extension (120 business days after 2018-02-07) is block-bootstrapped from real NVDA returns with volatility
x2.5 and volume x3. It is synthetic, clearly marked by the file name and a provenance file, and is used only to
exercise drift detection and retraining. It is never presented as real NVDA data and is not the serving dataset.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from nvda_agent.data import file_sha256, validate_bars  # noqa: E402


def main(src="data/nvda.csv", dst="data/nvda_synthetic_shift.csv", n=120, seed=830):
    dev = pd.read_csv(ROOT / src, dtype={"date": str})
    rng = np.random.default_rng(seed)
    r = np.diff(np.log(dev["close"].to_numpy(float)))
    hl = np.log(dev["high"] / dev["low"]).to_numpy(float)[1:]
    vol = dev["volume"].to_numpy(float)[1:]
    d = dt.date.fromisoformat(dev["date"].iloc[-1])
    last = float(dev["close"].iloc[-1])
    rows = []
    while len(rows) < n:
        d += dt.timedelta(days=1)
        if d.weekday() >= 5:
            continue
        i = int(rng.integers(0, len(r)))
        close = last * float(np.exp(r[i] * 2.5))
        op = last * float(np.exp(rng.normal(0, 0.005)))
        hi, lo = max(op, close) * float(np.exp(hl[i] * 1.25)), min(op, close) * float(np.exp(-hl[i] * 1.25))
        rows.append({"date": d.isoformat(), "open": round(op, 4), "high": round(hi, 4), "low": round(lo, 4),
                     "close": round(close, 4), "volume": int(vol[i] * 3)})
        last = close
    out = pd.concat([dev, pd.DataFrame(rows)], ignore_index=True)
    rep = validate_bars(out.to_dict("records"))
    assert rep.n_invalid == 0, rep.issues[:3]
    out.to_csv(ROOT / dst, index=False, lineterminator="\n")
    prov = {"file": Path(dst).name, "sha256": file_sha256(str(ROOT / dst)), "rows": int(len(out)),
            "real_rows": int(len(dev)), "synthetic_rows": n, "synthetic_from": rows[0]["date"],
            "synthetic_to": rows[-1]["date"], "generator": "scripts/make_shift_snapshot.py", "seed": seed,
            "shift": {"volatility_mult": 2.5, "volume_mult": 3},
            "warning": "rows after 2018-02-07 are SYNTHETIC, not real NVDA prices"}
    (ROOT / dst).with_suffix(".provenance.json").write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(prov, indent=2))


if __name__ == "__main__":
    main()
