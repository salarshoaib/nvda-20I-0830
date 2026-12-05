"""Training jobs: initial (offline CSV) and drift-triggered retraining (visible replay data).

Jobs run in a separate process so the agent keeps polling/submitting; they return plain dicts.
MLflow logging is best-effort with short timeouts: a tracking outage never blocks or fails a retrain.
"""
from __future__ import annotations

import json
import logging
import os
import time

import numpy as np
import pandas as pd

from .data import file_sha256, load_csv
from .gate import quality_gate
from .model import load_model, scores
from .policy import Policy
from .training import assemble_table, fit_candidate, labeled

log = logging.getLogger(__name__)

# Chosen by scripts/experiment.py (evidence/ml/walkforward.json): selection-period Brier, simplest LR within 1 SE.
CHOSEN = {"kind": "lr", "params": {"C": 0.01}, "lam": 0.25}


def _mlflow_log(tracking_uri: str, run_name: str, params: dict, metrics: dict, tags: dict,
                artifacts: list[str]) -> str | None:
    if not tracking_uri:
        return None
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "10")
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "1")
    try:
        import mlflow
        mlflow.set_tracking_uri(tracking_uri)
        mlflow.set_experiment("nvda-direction")
        with mlflow.start_run(run_name=run_name) as run:
            mlflow.log_params({k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in params.items()})
            mlflow.log_metrics({k: float(v) for k, v in metrics.items()
                                if isinstance(v, (int, float)) and np.isfinite(v)})
            mlflow.set_tags({k: str(v) for k, v in tags.items()})
            for a in artifacts:
                if a and os.path.exists(a):
                    mlflow.log_artifact(a)
            return run.info.run_id
    except Exception as exc:  # noqa: BLE001
        log.warning("mlflow logging failed: %s", exc)
        return None


def mlflow_tag_run(tracking_uri: str, run_id: str | None, tags: dict) -> None:
    if not (tracking_uri and run_id):
        return
    try:
        from mlflow.tracking import MlflowClient
        c = MlflowClient(tracking_uri)
        for k, v in tags.items():
            c.set_tag(run_id, k, str(v))
    except Exception as exc:  # noqa: BLE001
        log.warning("mlflow tag failed: %s", exc)


def initial_training(dataset_path: str, state_path: str, tracking_uri: str, data_version: str) -> dict:
    """Fit the chosen model on all labeled dev rows. Returns candidate info + metrics (not yet promoted)."""
    from .registry import Registry  # local import: subprocess friendly
    t0 = time.time()
    rep = load_csv(dataset_path)
    table = assemble_table(rep.valid)
    lab = labeled(table)
    model = fit_candidate(lab, CHOSEN["kind"], CHOSEN["params"], CHOSEN["lam"])
    model.meta.update({"data_sha256": file_sha256(dataset_path), "data_version": data_version,
                       "dataset": os.path.basename(dataset_path), "trigger": "initial"})
    reg = Registry(state_path)
    cand = reg.save_candidate(model)
    p_in = model.predict_proba(lab, lab["base"].to_numpy())
    in_sample = scores(p_in, lab["label"], lab["base"])
    wf_path = os.environ.get("WALKFORWARD_PATH") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "evidence", "ml", "walkforward.json")
    wf = {}
    if os.path.exists(wf_path):
        with open(wf_path, encoding="utf-8") as f:
            wf = json.load(f)
    oos = wf.get("holdout", {}).get(f"lr_c0.01@{CHOSEN['lam']}", {})
    metrics = {f"insample_{k}": v for k, v in in_sample.items() if isinstance(v, float)}
    metrics.update({f"holdout_{k}": v for k, v in oos.items() if isinstance(v, (int, float))})
    run_id = _mlflow_log(tracking_uri, "initial-training",
                         {**CHOSEN["params"], "kind": CHOSEN["kind"], "lambda": CHOSEN["lam"],
                          "train_rows": len(lab), "trained_through": model.meta["trained_through"],
                          "data_version": data_version, "data_sha256": model.meta["data_sha256"]},
                         metrics, {"trigger": "initial", "stage": "candidate"},
                         [cand["path"], wf_path])
    return {"candidate": cand, "metrics": metrics, "in_sample": in_sample, "oos_holdout": oos,
            "mlflow_run_id": run_id, "train_rows": int(len(lab)), "seconds": round(time.time() - t0, 2),
            "data_sha256": model.meta["data_sha256"], "data_version": data_version}


def retrain_job(dataset_path: str, api_bars: list[dict], incumbent: dict | None, policy_dict: dict,
                state_path: str, tracking_uri: str, trigger: dict) -> dict:
    """Drift-triggered retrain on currently visible data + gate. Runs in a worker process."""
    from .registry import Registry
    policy = Policy(**policy_dict)
    t0 = time.time()
    dev = load_csv(dataset_path).valid if dataset_path and os.path.exists(dataset_path) else None
    api = pd.DataFrame(api_bars)
    table = assemble_table(dev, api if len(api) else None)
    lab = labeled(table)
    api_lab = lab[lab["source"] == "api"]
    out = {"trigger": trigger, "api_labeled_rows": int(len(api_lab)), "total_labeled_rows": int(len(lab)),
           "label_cutoff": str(lab["target_date"].max()) if len(lab) else None}
    inc_cutoff = (incumbent or {}).get("trained_through") or ""
    if len(api_lab) < policy.retrain_min_labeled_rows:
        return out | {"status": "BLOCKED", "reason": f"only {len(api_lab)} labeled replay rows "
                      f"(< {policy.retrain_min_labeled_rows})"}
    hold = api_lab.tail(policy.retrain_holdout_rows)
    hold = hold[hold["date"] > inc_cutoff]
    if len(hold) < policy.retrain_min_holdout_rows:
        return out | {"status": "BLOCKED", "reason": f"only {len(hold)} fresh holdout rows newer than incumbent cutoff "
                      f"{inc_cutoff} (< {policy.retrain_min_holdout_rows})"}
    train = lab[lab["target_date"] < hold["date"].min()]
    cand_model = fit_candidate(train, CHOSEN["kind"], CHOSEN["params"], CHOSEN["lam"],
                               halflife=policy.retrain_recency_halflife_rows)
    cand_model.meta.update({"trigger": trigger.get("evidence_id"), "data_version": trigger.get("data_version"),
                            "api_rows": int((train["source"] == "api").sum())})
    reg = Registry(state_path)
    cand = reg.save_candidate(cand_model)
    reloaded = load_model(cand["path"], cand["sha256"])
    base = hold["base"].to_numpy()
    cand_p = cand_model.predict_proba(hold, base)
    reload_ok = bool(np.allclose(reloaded.predict_proba(hold, base), cand_p))
    if incumbent and os.path.exists(incumbent["path"]):
        inc_p = load_model(incumbent["path"], incumbent["sha256"]).predict_proba(hold, base)
    else:
        inc_p = base
    gate = quality_gate(cand_p, inc_p, base, hold["label"].to_numpy(), policy, reload_ok, cand["sha256"])
    run_id = _mlflow_log(tracking_uri, "retrain", {**CHOSEN["params"], "kind": CHOSEN["kind"], "lambda": CHOSEN["lam"],
                                                   "train_rows": len(train), "trained_through":
                                                   cand_model.meta["trained_through"],
                                                   "holdout_start": hold["date"].min(),
                                                   "data_version": trigger.get("data_version")},
                         {"candidate_brier": gate["candidate_brier"], "incumbent_brier": gate["incumbent_brier"],
                          "baseline_brier": gate["baseline_brier"], "holdout_rows": gate["holdout_rows"]},
                         {"trigger": trigger.get("evidence_id"), "gate_passed": gate["passed"],
                          "stage": "candidate", "incumbent": (incumbent or {}).get("version")},
                         [cand["path"]])
    return out | {"status": "TRAINED", "candidate": cand, "gate": gate, "mlflow_run_id": run_id,
                  "train_rows": int(len(train)), "holdout_start": str(hold["date"].min()),
                  "holdout_end": str(hold["date"].max()), "seconds": round(time.time() - t0, 2)}
