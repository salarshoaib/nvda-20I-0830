"""Model selection experiment on the NVDA development CSV (walk-forward, past-only).

Selection period: test days before SELECT_END. Final holdout: test days from SELECT_END on, never used to choose
anything. Writes evidence/ml/walkforward.json.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from nvda_agent.data import file_sha256, load_csv  # noqa: E402
from nvda_agent.training import CANDIDATES, LAMBDAS, assemble_table, evaluate_grid, paired_bootstrap_se, walk_forward  # noqa: E402

FIRST_FOLD = "2015-07-01"
SELECT_END = "2017-02-01"


def main(csv_path: str, out_path: str) -> None:
    t0 = time.time()
    rep = load_csv(csv_path)
    bars = rep.valid
    table = assemble_table(bars)
    wf = walk_forward(table, FIRST_FOLD, bars["date"].max())
    pred = wf.predictions
    sel, hold = pred[pred["date"] < SELECT_END], pred[pred["date"] >= SELECT_END]
    grid_sel, grid_hold, grid_all = evaluate_grid(sel), evaluate_grid(hold), evaluate_grid(pred)
    # choose on the selection period only, by Brier
    ranked = sorted(((v["brier"], k) for k, v in grid_sel.items() if k != "baseline"))
    best_brier, best = ranked[0]
    name, lam = best.split("@")
    lam = float(lam)
    # simplicity preference: among LR candidates within 1 bootstrap SE of the best, prefer the strongest
    # regularization (smallest C) and the smallest lambda
    se = paired_bootstrap_se(sel, name, lam)["se"]
    simple = [k for b, k in ranked if b <= best_brier + se and k.startswith("lr_")]
    order = {"lr_c0.01": 0, "lr_c0.1": 1, "lr_c1": 2}
    if simple:
        chosen = sorted(simple, key=lambda k: (order[k.split("@")[0]], float(k.split("@")[1])))[0]
    else:
        chosen = best
    c_name, c_lam = chosen.split("@")[0], float(chosen.split("@")[1])
    result = {
        "dataset": {"path": Path(csv_path).name, "sha256": file_sha256(csv_path), "rows": int(len(bars))},
        "design": {"first_fold": FIRST_FOLD, "fold_length": "calendar quarter, expanding window",
                   "train_rule": "rows whose target (next-session) date < fold start",
                   "selection_period": f"test days < {SELECT_END}", "holdout_period": f"test days >= {SELECT_END}",
                   "candidates": {k: {"kind": v[0], "params": v[1]} for k, v in CANDIDATES.items()},
                   "lambdas": list(LAMBDAS),
                   "baseline": "rolling UP fraction of up to 60 visible labeled transitions, clipped [0.05,0.95]"},
        "folds": wf.folds,
        "n_test_days": {"selection": int(len(sel)), "holdout": int(len(hold)), "all": int(len(pred))},
        "best_by_selection_brier": best,
        "chosen": {"candidate": c_name, "lambda": c_lam, "kind": CANDIDATES[c_name][0],
                   "params": CANDIDATES[c_name][1], "rule": "lowest selection Brier; simplest LR within 1 SE"},
        "selection": grid_sel,
        "holdout": grid_hold,
        "all_folds": grid_all,
        "holdout_bootstrap_vs_baseline": paired_bootstrap_se(hold, c_name, c_lam),
        "selection_bootstrap_vs_baseline": paired_bootstrap_se(sel, c_name, c_lam),
        "runtime_seconds": round(time.time() - t0, 1),
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    keys = ["baseline", f"{c_name}@{c_lam}", f"{c_name}@1.0", best]
    for part, g in (("selection", grid_sel), ("holdout", grid_hold)):
        for k in dict.fromkeys(keys):
            v = g[k]
            print(f"{part:9s} {k:14s} brier={v['brier']:.4f} base={v['baseline_brier']:.4f} "
                  f"skill={v['brier_skill']:+.4f} acc={v['accuracy']:.3f} bacc={v['balanced_accuracy']:.3f}")
    print("chosen:", result["chosen"], "runtime", result["runtime_seconds"])


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/nvda.csv",
         sys.argv[2] if len(sys.argv) > 2 else "evidence/ml/walkforward.json")
