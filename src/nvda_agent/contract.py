"""Prediction envelope construction (README 'Prediction submission example')."""
from __future__ import annotations

import math

from .policy import ABSTAIN_REASONS, SCHEMA_VERSION, TARGET_SYMBOL

PAYLOAD_KEYS = ("schema_version", "roll_no", "session_id", "event_id", "symbol", "as_of", "target_date", "status",
                "direction", "probability_up", "model_version", "model_sha256", "trained_through", "data_sha256",
                "drift_detected", "reason_code")


def direction_for(p: float) -> str:
    return "UP" if p > 0.5 else "DOWN"


def predicted(*, roll_no, session_id, event_id, as_of, target_date, probability_up, model_version, model_sha256,
              trained_through, data_sha256, drift_detected) -> dict:
    p = float(probability_up)
    if not math.isfinite(p) or not 0.0 <= p <= 1.0:
        raise ValueError(f"probability_up must be finite in [0,1], got {p}")
    if trained_through and as_of and trained_through > as_of:
        raise ValueError("trained_through must not exceed as_of")
    p = round(p, 6)
    return {"schema_version": SCHEMA_VERSION, "roll_no": roll_no, "session_id": session_id, "event_id": event_id,
            "symbol": TARGET_SYMBOL, "as_of": as_of, "target_date": target_date, "status": "PREDICTED",
            "direction": direction_for(p), "probability_up": p, "model_version": model_version,
            "model_sha256": model_sha256, "trained_through": trained_through, "data_sha256": data_sha256,
            "drift_detected": bool(drift_detected), "reason_code": "OK"}


def abstained(*, roll_no, session_id, event_id, as_of, target_date, reason_code, model_version, model_sha256,
              trained_through, data_sha256, drift_detected) -> dict:
    if reason_code not in ABSTAIN_REASONS:
        raise ValueError(reason_code)
    if data_sha256 is None and reason_code != "INVALID_DATA":
        raise ValueError("data_sha256 may be null only for INVALID_DATA")
    return {"schema_version": SCHEMA_VERSION, "roll_no": roll_no, "session_id": session_id, "event_id": event_id,
            "symbol": TARGET_SYMBOL, "as_of": as_of, "target_date": target_date, "status": "ABSTAINED",
            "direction": None, "probability_up": None, "model_version": model_version,
            "model_sha256": model_sha256, "trained_through": trained_through, "data_sha256": data_sha256,
            "drift_detected": bool(drift_detected), "reason_code": reason_code}
