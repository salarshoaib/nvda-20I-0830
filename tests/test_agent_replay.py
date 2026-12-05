"""Agent against the in-process mock instructor API (the same mock used by the compose Layer 2 tests)."""
import concurrent.futures as cf
import dataclasses
import json
import os

import pytest
from fastapi.testclient import TestClient

from nvda_agent import metrics as M
from nvda_agent.agent import Agent
from nvda_agent.api import create_app
from nvda_agent.config import load_settings


@pytest.fixture
def mock():
    from mock_server import app as mock_app
    mock_app.W.reset()
    return mock_app


def make_agent(env, mock, policy_overrides=None):
    s = load_settings(dict(env, DATA_MODE="replay", MARKET_API_URL="http://mock", MARKET_API_TOKEN="mock-token",
                           SESSION_ID="mock-01"))
    if policy_overrides:
        s = dataclasses.replace(s, policy=dataclasses.replace(s.policy, **policy_overrides))
    a = Agent(s, executor=cf.ThreadPoolExecutor(1), sleep=lambda x: None)
    a.client._http = TestClient(mock.app, base_url="http://mock", headers={"Authorization": "Bearer mock-token"})
    a.bootstrap()
    return a


def admin(mock, path, body=None):
    return TestClient(mock.app).post(f"/admin/{path}", json=body or {}).json()


def events(a):
    path = os.path.join(a.s.evidence_path, "agent_events.jsonl")
    return [json.loads(x) for x in open(path, encoding="utf-8")]


def preds(a):
    path = os.path.join(a.s.evidence_path, "predictions.jsonl")
    return [json.loads(x) for x in open(path, encoding="utf-8")] if os.path.exists(path) else []


def test_waiting_then_one_decision_per_event(env, mock):
    a = make_agent(env, mock)
    a.tick()                                               # WAITING: warm-up, no prediction
    assert a.status["state"] == "WAITING" and not preds(a)
    admin(mock, "release")
    a.tick()
    a.tick()
    a.tick()                                               # repeated polls of the same event
    state = TestClient(mock.app).get("/admin/state").json()
    assert len(state["predictions"]) == 1
    p = state["predictions"][0]
    assert p["status"] == "PREDICTED" and p["model_version"].startswith("nvda-v1-")
    assert len([x for x in preds(a) if x["event_id"] == "evt-0001"]) == 1
    d = a.store.get_decision("mock-01", "evt-0001")
    assert d["status"] == "ACCEPTED" and d["receipt"]["receipt_id"]
    assert a.status["last_receipt_id"] == d["receipt"]["receipt_id"]
    assert d["payload"]["trained_through"] <= d["payload"]["as_of"]
    assert d["payload"]["target_date"] == mock.W.session()["next_session"]     # server's next_session
    a.flush_outbox()
    assert "DRIFT_CHECK" in TestClient(mock.app).get("/admin/state").json()["evidence_actions"]


def test_restart_does_not_change_or_duplicate_decision(env, mock):
    a = make_agent(env, mock)
    a.tick()
    admin(mock, "release")
    a.tick()
    first = a.store.get_decision("mock-01", "evt-0001")
    b = make_agent(env, mock)                              # same state volume = container restart
    b.tick()
    b.tick()
    again = b.store.get_decision("mock-01", "evt-0001")
    assert again["payload"] == first["payload"] and again["receipt"] == first["receipt"]
    assert len(TestClient(mock.app).get("/admin/state").json()["predictions"]) == 1


def test_transient_errors_retry_identical_payload(env, mock):
    a = make_agent(env, mock)
    a.tick()
    admin(mock, "release")
    admin(mock, "fault", {"path": "predictions", "status": 503, "count": 1})
    admin(mock, "fault", {"path": "predictions", "status": 429, "retry_after": 0, "count": 1})
    a.tick()
    attempts = [p for p in preds(a) if p["event_id"] == "evt-0001"]
    assert [p["http_status"] for p in attempts] == [503, 429, 201]
    assert all(p["payload"] == attempts[0]["payload"] for p in attempts)
    assert attempts[-1]["receipt"]["receipt_id"]


def test_pending_decision_after_crash_resends_same_payload(env, mock):
    a = make_agent(env, mock)
    a.tick()
    admin(mock, "release")
    admin(mock, "fault", {"path": "predictions", "status": 401, "count": 1})
    a.tick()                                               # 401 -> AUTH_ERROR, no blind retry
    d = a.store.get_decision("mock-01", "evt-0001")
    assert d["status"] == "AUTH_ERROR"
    assert len([p for p in preds(a) if p["event_id"] == "evt-0001"]) == 1


def test_invalid_latest_bar_abstains(env, mock):
    a = make_agent(env, mock)
    a.tick()
    admin(mock, "release", {"mutation": {"kind": "null_close_latest"}})
    before = M.VALIDATION_FAILURES._value.get()
    a.tick()
    d = a.store.get_decision("mock-01", "evt-0001")["payload"]
    assert d["status"] == "ABSTAINED" and d["reason_code"] == "INVALID_DATA" and d["probability_up"] is None
    assert d["data_sha256"] and isinstance(d["drift_detected"], bool)
    assert M.VALIDATION_FAILURES._value.get() == before + 1
    assert any(e["action"] == "VALIDATE" and e["outcome"] == "INVALID_ROWS" for e in events(a))


def test_old_bad_row_dropped_then_repaired_and_raw_preserved(env, mock):
    a = make_agent(env, mock)
    a.tick()
    admin(mock, "release", {"mutation": {"kind": "bad_ohlc_old"}})
    a.tick()
    d1 = a.store.get_decision("mock-01", "evt-0001")["payload"]
    assert d1["status"] == "PREDICTED"                    # an old malformed row does not block the forecast
    bad_date = mock.W.visible()[-5]["date"]
    assert bad_date not in {b["date"] for b in a.store.bars("mock-01")}
    admin(mock, "release")                                 # next snapshot repairs it
    a.tick()
    assert bad_date in {b["date"] for b in a.store.bars("mock-01")}
    snaps = os.listdir(os.path.join(a.s.evidence_path, "snapshots"))
    raw = open(os.path.join(a.s.evidence_path, "snapshots", "mock-01__evt-0001.json"), "rb").read()
    assert len(snaps) >= 3 and b'"bars"' in raw


def test_event_mismatch_discarded_then_repolled(env, mock):
    a = make_agent(env, mock)
    a.tick()
    admin(mock, "release")
    admin(mock, "fault", {"path": "bars_event_mismatch"})
    a.tick()
    assert a.store.get_decision("mock-01", "evt-0001") is None
    assert any(e["outcome"] == "EVENT_MISMATCH_DISCARDED" for e in events(a))
    a.tick()
    assert a.store.get_decision("mock-01", "evt-0001")["status"] == "ACCEPTED"


def test_closed_event_gets_no_new_submission(env, mock):
    a = make_agent(env, mock)
    a.tick()
    admin(mock, "release")
    admin(mock, "close")
    a.tick()
    assert a.store.get_decision("mock-01", "evt-0001") is None
    assert a.status["state"] == "CLOSED"


def test_drift_triggers_retrain_blocked_then_resumes(env, mock):
    a = make_agent(env, mock, {"retrain_min_labeled_rows": 715, "retrain_min_events_between": 1,
                               "alert_cooldown_events": 1000})
    a.tick()
    for i in range(30):
        admin(mock, "release", {"shift": {"vol_mult": 4.0, "volume_mult": 5.0}} if i == 0 else None)
        a.tick()
        if a.retrain_future:
            a.retrain_future.result()
        a.check_retrain()
    ev = events(a)
    assert any(e["action"] == "DRIFT_CHECK" and e["outcome"] == "DETECTED" for e in ev)
    assert any(e["action"] == "RETRAIN_REQUESTED" and e["outcome"] == "QUEUED" for e in ev)
    blocked = [e for e in ev if e["outcome"] == "BLOCKED_INSUFFICIENT_DATA"]
    trained = [e for e in ev if e["action"] == "TRAIN" and e["outcome"] == "SUCCEEDED"
               and e["details"].get("trigger_evidence_id")]
    assert blocked, "first attempt must be blocked (not enough labeled replay rows)"
    assert trained, "retrain must resume automatically once enough data is visible"
    qc = [e for e in ev if e["action"] == "QUALITY_CHECK" and e["details"].get("checks")]
    assert qc and qc[-1]["outcome"] in ("PASSED", "FAILED")
    outcome = [e for e in ev if e["action"] in ("PROMOTE", "REJECT") and e["details"].get("new_version")
               or e["action"] == "REJECT"]
    assert outcome
    if qc[-1]["outcome"] == "PASSED":
        assert a.registry.serving()[1]["version"].startswith("nvda-v2-")
    assert len(TestClient(mock.app).get("/admin/state").json()["predictions"]) == 30


def test_finished_settles_labels_and_keeps_evidence(env, mock):
    a = make_agent(env, mock)
    a.tick()
    for _ in range(3):
        admin(mock, "release")
        a.tick()
    admin(mock, "finish")
    a.tick()
    assert a.status["state"] == "FINISHED"
    assert len(a.store.matured_rows("mock-01")) == 3       # final bar settles the last forecast
    while a.store.outbox_depth():
        assert a.flush_outbox() > 0
    assert a.store.outbox_depth() == 0
    receipts = open(os.path.join(a.s.evidence_path, "agent_receipts.jsonl"), encoding="utf-8").read()
    assert "mock-token" not in receipts and "Bearer" not in receipts
    a.tick()                                               # no crash after FINISHED


def test_api_endpoints_and_metric_names(env, mock):
    a = make_agent(env, mock)
    c = TestClient(create_app(a.s, agent=a, start_agent=False))
    assert c.get("/health").json() == {"status": "ok", "roll_no": "20I-0830"}
    home = c.get("/")
    assert home.status_code == 200 and home.headers["content-type"].startswith("text/html")
    assert "/prediction/latest" in home.text and "token" not in home.text.lower()
    assert "20I-0830" not in home.text                     # roll number comes from /health at runtime
    assert c.get("/prediction/latest").status_code == 404
    r = c.get("/ready")
    assert r.status_code == 200 and r.json()["model_version"].startswith("nvda-v1-")
    st = c.get("/agent/status").json()
    assert set(st) == {"roll_no", "last_event_id", "state", "last_action", "model_version", "drift_detected",
                       "last_receipt_id"}
    a.tick()
    admin(mock, "release")
    a.tick()
    latest = c.get("/prediction/latest").json()
    assert latest["event_id"] == "evt-0001" and "token" not in json.dumps(latest).lower()
    text = c.get("/metrics").text
    for name in ('nvda_predictions_total{status="PREDICTED"}', 'nvda_predictions_total{status="ABSTAINED"}',
                 "nvda_data_validation_failures_total", "nvda_drift_detected",
                 'nvda_model_retrains_total{outcome="promoted"}', 'nvda_model_retrains_total{outcome="rejected"}',
                 'nvda_model_retrains_total{outcome="failed"}', "nvda_prediction_latency_seconds_bucket",
                 "nvda_submission_failures_total"):
        assert name in text, name


def test_offline_mode_never_builds_a_client(env):
    s = load_settings(env)
    a = Agent(s)
    assert a.client is None
    c = TestClient(create_app(None, config_error="CONFIGURATION ERROR: DATA_MODE=replay requires MARKET_API_URL",
                              start_agent=False))
    assert c.get("/health").status_code == 200
    r = c.get("/ready")
    assert r.status_code == 503 and "MARKET_API_URL" in r.json()["error"]


# ---------------- drift -> retrain -> quality gate -> promote / reject (end to end through the agent) -------------
def _run_drift_events(a, mock, n=28):
    for i in range(n):
        admin(mock, "release", {"shift": {"vol_mult": 4.0, "volume_mult": 5.0}} if i == 0 else None)
        a.tick()
        if a.retrain_future:
            a.retrain_future.result()
        a.check_retrain()


RETRAIN_POLICY = {"retrain_min_labeled_rows": 600, "retrain_min_events_between": 1, "alert_cooldown_events": 1000}


def _seed_incumbent(env, poisoned: bool):
    """Put a serving model in the registry before the agent starts (as if promoted earlier)."""
    from nvda_agent.data import load_csv
    from nvda_agent.registry import Registry
    from nvda_agent.training import assemble_table, fit_candidate, labeled
    lab = labeled(assemble_table(load_csv(env["DATASET_PATH"]).valid))
    if poisoned:
        lab = lab.assign(label=1 - lab["label"])
        m = fit_candidate(lab, "lr", {"C": 10.0}, 1.0)
    else:
        m = fit_candidate(lab, "lr", {"C": 0.01}, 0.25)
    reg = Registry(env["STATE_PATH"])
    return reg.promote(reg.save_candidate(m), "seeded incumbent for test")


def test_short_replay_drift_reaches_gate_decision_with_default_policy(env, mock):
    """With default gate thresholds, a short replay (20 events) must get past BLOCKED to a real gate decision."""
    a = make_agent(env, mock, {"retrain_min_events_between": 1})
    a.tick()
    _run_drift_events(a, mock, n=20)
    ev = events(a)
    assert any(e["action"] == "DRIFT_CHECK" and e["outcome"] == "DETECTED" for e in ev)
    qc = [e for e in ev if e["action"] == "QUALITY_CHECK" and e["details"].get("checks")]
    assert qc, [(e["action"], e["outcome"]) for e in ev if e["action"] in ("TRAIN", "RETRAIN_REQUESTED")]
    assert 5 <= qc[0]["details"]["holdout_rows"] <= 30
    decided = [e for e in ev if (e["action"], e["outcome"]) in (("PROMOTE", "SERVING"), ("REJECT", "INCUMBENT_KEPT"))]
    assert decided
    serving = a.registry.serving()[1]["version"]
    assert len(decided) >= 2  # bootstrap PROMOTE + the retrain decision
    assert serving.startswith("nvda-v2-" if decided[-1]["action"] == "PROMOTE" else "nvda-v1-")


def test_drift_retrain_gate_promotes_and_new_model_serves(env, mock):
    old = _seed_incumbent(env, poisoned=True)               # weak incumbent -> a fresh candidate must beat it
    a = make_agent(env, mock, RETRAIN_POLICY)
    assert a.registry.serving()[1]["version"] == old["version"]
    a.tick()
    before = M.RETRAINS.labels(outcome="promoted")._value.get()
    _run_drift_events(a, mock)
    ev = events(a)
    detected = [e for e in ev if e["action"] == "DRIFT_CHECK" and e["outcome"] == "DETECTED"]
    queued = [e for e in ev if e["action"] == "RETRAIN_REQUESTED" and e["outcome"] == "QUEUED"]
    qc = [e for e in ev if e["action"] == "QUALITY_CHECK" and e["details"].get("checks")]
    promote = [e for e in ev if e["action"] == "PROMOTE" and e["outcome"] == "SERVING"]
    assert detected and queued and qc and promote
    assert queued[0]["event_id"] == detected[0]["event_id"]            # alert -> automatic retrain request
    assert qc[0]["outcome"] == "PASSED" and qc[0]["details"]["candidate_brier"] < qc[0]["details"]["incumbent_brier"]
    p = promote[0]["details"]
    assert p["old_version"] == old["version"] and p["new_version"] != old["version"] and p["serving_confirmed"]
    new = a.registry.serving()[1]
    assert new["version"] == p["new_version"] and new["sha256"] == p["new_sha256"]
    assert M.RETRAINS.labels(outcome="promoted")._value.get() == before + 1
    last = a.store.latest_decision()["payload"]                       # later predictions use the promoted model
    assert last["model_version"] == new["version"] and last["model_sha256"] == new["sha256"]
    assert last["trained_through"] <= last["as_of"]
    while a.store.outbox_depth():
        assert a.flush_outbox() > 0
    central = TestClient(mock.app).get("/admin/state").json()["evidence_actions"]
    for action in ("DRIFT_CHECK", "RETRAIN_REQUESTED", "TRAIN", "QUALITY_CHECK", "PROMOTE"):
        assert action in central, action


def test_drift_retrain_gate_rejects_poisoned_candidate_incumbent_keeps_serving(env, mock, monkeypatch):
    import nvda_agent.trainer as T
    real_fit = T.fit_candidate

    def poisoned_fit(train, kind, params, lam, **kw):                          # simulate poisoned training data
        return real_fit(train.assign(label=1 - train["label"]), "lr", {"C": 10.0}, 1.0)

    monkeypatch.setattr(T, "fit_candidate", poisoned_fit)
    old = _seed_incumbent(env, poisoned=False)
    a = make_agent(env, mock, RETRAIN_POLICY)
    a.tick()
    before = M.RETRAINS.labels(outcome="rejected")._value.get()
    _run_drift_events(a, mock)
    ev = events(a)
    qc = [e for e in ev if e["action"] == "QUALITY_CHECK" and e["details"].get("checks")]
    reject = [e for e in ev if e["action"] == "REJECT"]
    assert qc and qc[0]["outcome"] == "FAILED" and not qc[0]["details"]["checks"]["beats_incumbent"]
    assert reject and reject[0]["details"]["incumbent_version"] == old["version"]
    assert not [e for e in ev if e["action"] == "PROMOTE" and e["outcome"] == "SERVING"]
    assert a.registry.serving()[1]["version"] == old["version"]       # incumbent keeps serving
    assert a.store.latest_decision()["payload"]["model_version"] == old["version"]
    assert M.RETRAINS.labels(outcome="rejected")._value.get() == before + 1
    rejected_files = [f for f in os.listdir(a.registry.dir) if f.startswith("rejected-")]
    assert rejected_files                                              # kept for provenance, never served


def test_retry_after_is_never_undercut(env, mock):
    """429 Retry-After on predictions, session and bars: the agent never comes back earlier than asked."""
    a = make_agent(env, mock)
    slept: list[float] = []
    a.sleep = slept.append
    a.tick()
    admin(mock, "release", {"window": 600})
    admin(mock, "fault", {"path": "predictions", "status": 429, "retry_after": 7, "count": 2})
    a.tick()
    assert len(slept) == 2 and min(slept) >= 7.0
    assert a.store.get_decision("mock-01", "evt-0001")["status"] == "ACCEPTED"
    admin(mock, "fault", {"path": "session", "status": 429, "retry_after": 45, "count": 1})
    assert a.tick() >= 45.0                                # no 30 s cap when the server sets Retry-After
    admin(mock, "release", {"window": 600})
    admin(mock, "fault", {"path": "bars", "status": 429, "retry_after": 12, "count": 1})
    assert a.tick() >= 12.0                                # rate-limited bars fetch waits Retry-After, not poll


def test_read_only_replica_serves_writer_state_and_never_submits(env, mock):
    """Kubernetes scaling: reader replicas share the writer's volume, never poll or submit."""
    a = make_agent(env, mock)
    a.tick()
    admin(mock, "release")
    a.tick()
    reader = Agent(a.s)
    c = TestClient(create_app(a.s, agent=reader, start_agent=True, read_only=True))
    with c:
        r = c.get("/ready").json()
        assert r["ready"] and r["model_version"] == a.registry.current_entry()["version"]
        assert c.get("/agent/status").json()["last_event_id"] == "evt-0001"
        assert c.get("/prediction/latest").json()["event_id"] == "evt-0001"
    assert len(TestClient(mock.app).get("/admin/state").json()["predictions"]) == 1
