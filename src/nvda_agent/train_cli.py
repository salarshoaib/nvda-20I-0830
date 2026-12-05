"""`make train`: train on the data visible to this deployment and run it through the quality gate.

offline: the development CSV (DATASET_PATH). replay: the CSV plus the clean replay history stored by the agent.
The result is registered only if it passes the gate (or there is no serving model yet).
"""
from __future__ import annotations

import json
import os
import sys

from .config import load_settings
from .registry import Registry
from .store import Store
from .trainer import initial_training, retrain_job


def main() -> int:
    s = load_settings()
    reg = Registry(s.state_path)
    _, current = reg.load_current()
    if not s.replay:
        res = initial_training(s.dataset_path, s.state_path, s.mlflow_tracking_uri, "nvda.csv")
        cand = res["candidate"]
        out = {"mode": "offline", "candidate_sha256": cand["sha256"], "trained_through": cand["trained_through"],
               "train_rows": res["train_rows"], "walkforward_holdout": res["oos_holdout"],
               "mlflow_run_id": res["mlflow_run_id"]}
        if current is None:
            entry = reg.promote(cand, "make train (no serving model)", {"mlflow_run_id": res["mlflow_run_id"]})
            out["promoted"] = entry["version"]
        elif current["sha256"] == cand["sha256"]:
            reg.discard(cand)
            out["promoted"] = None
            out["note"] = "identical to serving model (deterministic training); incumbent kept"
        else:
            reg.discard(cand)
            out["promoted"] = None
            out["note"] = "offline retrain kept as candidate only; serving model changes only through the gate"
        print(json.dumps(out, indent=2))
        return 0
    store = Store(os.path.join(s.state_path, "agent.db"))
    res = retrain_job(s.dataset_path, store.bars(s.session_id), current, s.policy.as_dict(), s.state_path,
                      s.mlflow_tracking_uri, {"evidence_id": "manual-make-train", "data_version": s.session_id})
    if res["status"] == "TRAINED" and res["gate"]["passed"]:
        entry = reg.promote(res["candidate"], "make train (gate passed)", {"mlflow_run_id": res["mlflow_run_id"]})
        res["promoted"] = entry["version"]
    elif res["status"] == "TRAINED":
        reg.discard(res["candidate"])
        res["promoted"] = None
    print(json.dumps(res, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
