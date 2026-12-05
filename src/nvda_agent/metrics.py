"""Prometheus metrics. Required names from the README plus operational extras; all series exist from startup."""
from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, Info

REGISTRY = CollectorRegistry()

PREDICTIONS = Counter("nvda_predictions_total", "Accepted prediction records by status", ["status"],
                      registry=REGISTRY)
VALIDATION_FAILURES = Counter("nvda_data_validation_failures_total",
                              "Newly seen invalid bars (data-quality events)", registry=REGISTRY)
DRIFT = Gauge("nvda_drift_detected", "1 if data or performance drift is currently detected", registry=REGISTRY)
RETRAINS = Counter("nvda_model_retrains_total", "Retraining outcomes", ["outcome"], registry=REGISTRY)
LATENCY = Histogram("nvda_prediction_latency_seconds", "Event processing time from fetch to decision submitted "
                    "(excludes polling)", buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 45, 90),
                    registry=REGISTRY)
SUBMISSION_FAILURES = Counter("nvda_submission_failures_total", "Failed prediction POST attempts", registry=REGISTRY)

# extras
HEARTBEAT = Gauge("nvda_agent_heartbeat_timestamp_seconds", "Last agent loop iteration (unix time)",
                  registry=REGISTRY)
LAST_EVENT = Gauge("nvda_last_event_timestamp_seconds", "When the last OPEN event was processed", registry=REGISTRY)
OUTBOX = Gauge("nvda_evidence_outbox_depth", "Central evidence records waiting for delivery", registry=REGISTRY)
EVIDENCE_SENT = Counter("nvda_evidence_deliveries_total", "Central evidence delivery results", ["result"],
                        registry=REGISTRY)
MATURED = Counter("nvda_labels_matured_total", "Forecasts whose outcome became observable", registry=REGISTRY)
ROLLING_BRIER = Gauge("nvda_rolling_brier", "Rolling Brier score on matured forecasts", ["predictor"],
                      registry=REGISTRY)
DRIFT_STAT = Gauge("nvda_drift_statistic", "Latest drift statistics", ["statistic"], registry=REGISTRY)
RETRAIN_REQUESTS = Counter("nvda_retrain_requests_total", "Retrain requests by trigger/result", ["result"],
                           registry=REGISTRY)
MODEL_INFO = Info("nvda_model", "Serving model", registry=REGISTRY)
PHASE = Gauge("nvda_agent_phase", "Current agent state (1 for the active state)", ["state"], registry=REGISTRY)
CONFIG_OK = Gauge("nvda_config_valid", "1 if the runtime configuration is valid", registry=REGISTRY)
LAST_PROB = Gauge("nvda_last_probability_up", "Last submitted probability_up", registry=REGISTRY)

STATES = ("STARTING", "CONFIG_ERROR", "OFFLINE_READY", "WAITING", "PROCESSING", "SUBMITTED", "CLOSED",
          "FINISHED", "BACKOFF")


def init_series() -> None:
    for s in ("PREDICTED", "ABSTAINED"):
        PREDICTIONS.labels(status=s)
    for o in ("promoted", "rejected", "failed"):
        RETRAINS.labels(outcome=o)
    for r in ("accepted", "retry", "rejected"):
        EVIDENCE_SENT.labels(result=r)
    for r in ("started", "blocked", "debounced"):
        RETRAIN_REQUESTS.labels(result=r)
    for p in ("model", "baseline"):
        ROLLING_BRIER.labels(predictor=p)
    for s in ("ks_p", "vol_ratio", "mean_z", "volume_z", "perf_excess"):
        DRIFT_STAT.labels(statistic=s)
    set_state("STARTING")
    DRIFT.set(0)


def set_state(state: str) -> None:
    for s in STATES:
        PHASE.labels(state=s).set(1 if s == state else 0)
