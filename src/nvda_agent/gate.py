"""Frozen quality gate. A candidate replaces the incumbent only if every criterion passes."""
from __future__ import annotations

import numpy as np

from .model import brier
from .policy import Policy


def quality_gate(cand_p, inc_p, base_p, y, policy: Policy, reload_ok: bool, sha: str | None) -> dict:
    cand_p, inc_p, base_p, y = (np.asarray(a, float) for a in (cand_p, inc_p, base_p, y))
    cb, ib, bb = brier(cand_p, y), brier(inc_p, y), brier(base_p, y)
    checks = {
        "beats_incumbent": cb <= ib - policy.gate_min_brier_improvement,
        "not_worse_than_baseline": cb <= bb + policy.gate_max_baseline_excess,
        "probabilities_valid": bool(np.all(np.isfinite(cand_p)) and np.all((cand_p >= 0) & (cand_p <= 1))),
        "non_degenerate": float(np.std(cand_p)) > policy.gate_min_prob_std,
        "reload_reproduces": bool(reload_ok),
        "hash_computed": bool(sha) and len(sha) == 64,
    }
    return {"passed": all(checks.values()), "checks": checks,
            "candidate_brier": cb, "incumbent_brier": ib, "baseline_brier": bb, "holdout_rows": int(len(y)),
            "criteria": {"min_brier_improvement": policy.gate_min_brier_improvement,
                         "max_baseline_excess": policy.gate_max_baseline_excess,
                         "min_prob_std": policy.gate_min_prob_std}}
