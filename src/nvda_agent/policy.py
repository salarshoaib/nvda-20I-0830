"""Frozen decision criteria (drift, retraining, quality gate, abstention).

These values are part of the submitted implementation and are justified in DECISIONS.md. They are NOT read from
the environment in replay mode (see config.effective_policy). Changing them after the freeze is not allowed.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

TARGET_SYMBOL = "NVDA"  # the only symbol this service predicts, never a runtime setting
SCHEMA_VERSION = "1.0"
ABSTAIN_REASONS = ("INVALID_DATA", "INSUFFICIENT_DATA", "MODEL_UNAVAILABLE", "DRIFT_UNSAFE")
AGENT_ACTIONS = (
    "FETCH", "VALIDATE", "DRIFT_CHECK", "RETRAIN_REQUESTED", "TRAIN", "QUALITY_CHECK",
    "PROMOTE", "REJECT", "PREDICT", "SUBMIT", "ABSTAIN", "ERROR",
)


@dataclass(frozen=True)
class Policy:
    # ---- data drift (computed on the NVDA series the agent actually receives) ----
    drift_recent_window: int = 30        # most recent valid bars compared against the reference
    drift_reference_window: int = 250    # bars immediately before the recent window (~1 trading year)
    drift_min_samples: int = 20          # no data-drift decision with fewer recent valid returns
    drift_min_reference: int = 100       # ... or fewer reference returns
    # thresholds, calibrated on the development history (see evidence/ml/drift_calibration.json)
    drift_ks_return_p: float = 0.001     # two-sample KS on 1-day log returns: p below this = shift
    drift_vol_ratio_hi: float = 2.0      # recent std / reference std above this = volatility regime change
    drift_vol_ratio_lo: float = 0.4      # ... or below this
    drift_mean_z: float = 4.0            # |mean recent return| / (ref std / sqrt(n)) above this = return shift
    drift_volume_z: float = 2.5          # (median recent log volume - ref median) / ref robust std above this
    # ---- performance drift / bias (matured labels only) ----
    perf_min_matured: int = 20           # matured predictions needed before judging performance
    perf_window: int = 30                # rolling window of matured predictions
    perf_brier_excess: float = 0.05      # model Brier - baseline Brier above this = bias alert
    # ---- alert debounce and retraining ----
    alert_cooldown_events: int = 10      # an alert re-fires only after a clear->detected transition or this many events
    retrain_min_events_between: int = 5  # at most one retrain start per this many events
    retrain_min_labeled_rows: int = 120  # labeled rows from the replay source required to retrain safely
    retrain_holdout_rows: int = 30       # most recent labeled rows reserved for the quality gate
    retrain_min_holdout_rows: int = 5    # fresh rows (newer than the incumbent's cutoff) needed to judge; a 10-day
                                         # replay yields ~9, so 20 would block every retrain (DECISIONS.md D11)
    retrain_recency_halflife_rows: int = 250  # candidate sample weights halve every this many rows back in time
    # ---- quality gate ----
    gate_min_brier_improvement: float = 0.0005   # candidate must beat incumbent Brier by at least this
    gate_max_baseline_excess: float = 0.005      # candidate Brier may exceed the baseline by at most this
    gate_min_prob_std: float = 1e-6              # predictions must not be constant (degenerate)
    # ---- prediction ----
    prob_clip_lo: float = 0.05
    prob_clip_hi: float = 0.95
    baseline_window: int = 60            # base rate = UP fraction of up to 60 latest labeled transitions
    min_feature_bars: int = 61           # valid bars needed to compute model features for the latest row
    drift_unsafe_vol_ratio: float = 6.0  # only if volatility jumps beyond this do we abstain DRIFT_UNSAFE

    def as_dict(self) -> dict:
        return asdict(self)


FROZEN_POLICY = Policy()

# Environment variables that may tune the policy in OFFLINE experiments only.
OFFLINE_OVERRIDES = {
    "DRIFT_RECENT_WINDOW": ("drift_recent_window", int),
    "DRIFT_REFERENCE_WINDOW": ("drift_reference_window", int),
    "DRIFT_MIN_SAMPLES": ("drift_min_samples", int),
    "GATE_MIN_BRIER_IMPROVEMENT": ("gate_min_brier_improvement", float),
    "GATE_MAX_BASELINE_EXCESS": ("gate_max_baseline_excess", float),
}
