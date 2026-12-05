"""Layer 2: drive the REAL compose stack (DATA_MODE=replay -> mock-api) through scripted scenarios.

Prereq: .env with DATA_MODE=replay, MARKET_API_URL=http://mock-api:9000, MARKET_API_TOKEN=mock-token,
SESSION_ID=mock-01; `docker compose --profile mock up --build -d`. Writes evidence/verification/layer2.json.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

APP, MOCK, PROM = "http://localhost:8000", "http://localhost:9000", "http://localhost:9090"
ROOT = Path(__file__).resolve().parents[1]
results: list[dict] = []


def check(name: str, ok: bool, detail=None) -> None:
    results.append({"check": name, "pass": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name, "" if detail is None else json.dumps(detail, default=str)[:300])


def admin(path, body=None):
    return httpx.post(f"{MOCK}/admin/{path}", json=body or {}, timeout=30).json()


def mstate():
    return httpx.get(f"{MOCK}/admin/state", timeout=30).json()


def wait_for(cond, timeout=60, every=1.0):
    t = time.time()
    while time.time() - t < timeout:
        try:
            v = cond()
            if v:
                return v
        except Exception:  # noqa: BLE001
            pass
        time.sleep(every)
    return None


def n_preds():
    return len(mstate()["predictions"])


def release(body=None, expect=None):
    before = n_preds()
    admin("release", body)
    ok = wait_for(lambda: n_preds() >= (expect or before + 1), 60, 0.5)
    return ok


def metric(name):
    text = httpx.get(f"{APP}/metrics", timeout=10).text
    vals = [float(line.split()[-1]) for line in text.splitlines() if line.startswith(name)]
    return sum(vals) if vals else None


def main() -> int:
    check("app ready", bool(wait_for(lambda: httpx.get(f"{APP}/ready").status_code == 200, 240)))
    admin("reset")
    subprocess.run(["docker", "compose", "restart", "app"], cwd=ROOT, check=True, capture_output=True)
    check("app ready after reset+restart", bool(wait_for(lambda: httpx.get(f"{APP}/ready").status_code == 200, 240)))
    check("WAITING phase, no prediction", wait_for(lambda: httpx.get(f"{APP}/agent/status").json()["state"]
                                                   == "WAITING", 30) and n_preds() == 0)
    # clean progression
    for _ in range(5):
        release()
    st = mstate()
    check("5 clean events -> 5 accepted predictions", len(st["predictions"]) == 5,
          [p["status"] for p in st["predictions"]])
    time.sleep(5)
    check("repeated polls create no extra decisions", n_preds() == 5)
    # malformed latest bar -> INVALID_DATA
    release({"mutation": {"kind": "null_close_latest"}})
    p = mstate()["predictions"][-1]
    check("null close -> ABSTAINED/INVALID_DATA", p["status"] == "ABSTAINED" and p["reason_code"] == "INVALID_DATA", p)
    release({"mutation": {"kind": "negative_volume_latest"}})
    check("negative volume -> INVALID_DATA", mstate()["predictions"][-1]["reason_code"] == "INVALID_DATA")
    release({"mutation": {"kind": "duplicate_date_latest"}})
    check("duplicate date -> INVALID_DATA", mstate()["predictions"][-1]["reason_code"] == "INVALID_DATA")
    release({"mutation": {"kind": "bad_ohlc_old"}})
    check("old bad OHLC row -> still PREDICTED", mstate()["predictions"][-1]["status"] == "PREDICTED")
    release()
    check("repaired snapshot next event -> PREDICTED", mstate()["predictions"][-1]["status"] == "PREDICTED")
    check("validation failures metric > 0", (metric("nvda_data_validation_failures_total") or 0) >= 4,
          metric("nvda_data_validation_failures_total"))
    # transient errors
    admin("fault", {"path": "predictions", "status": 503, "count": 1})
    admin("fault", {"path": "predictions", "status": 429, "retry_after": 1, "count": 1})
    release()
    check("503 + 429 retried, accepted", mstate()["predictions"][-1]["status"] in ("PREDICTED", "ABSTAINED"))
    check("submission failure metric counted", (metric("nvda_submission_failures_total") or 0) >= 2)
    # event id mismatch
    admin("fault", {"path": "bars_event_mismatch"})
    check("event mismatch discarded then recovered", bool(release()))
    # kill/restart mid-event: release with a long window, restart app immediately
    admin("fault", {"path": "predictions", "status": 503, "count": 3})
    before = n_preds()
    admin("release", {"window": 120})
    time.sleep(1.5)
    subprocess.run(["docker", "compose", "restart", "app"], cwd=ROOT, check=True, capture_output=True)
    check("restart mid-event: exactly one accepted decision",
          bool(wait_for(lambda: n_preds() == before + 1, 240)) and n_preds() == before + 1)
    # volatility/volume shift -> drift -> retrain request (blocked then resumes as data accrues)
    release({"shift": {"vol_mult": 4.0, "volume_mult": 5.0}})
    for _ in range(26):          # the drift window is 30 bars: let most of it fill with post-shift data
        release()
        if metric("nvda_drift_detected") == 1.0:
            break
    for _ in range(3):
        release()
    detected_any = subprocess.run(["docker", "compose", "exec", "-T", "app", "grep", "-c", '"outcome": "DETECTED"',
                                   "/evidence/agent_events.jsonl"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    drift = 1.0 if detected_any not in ("", "0") else (metric("nvda_drift_detected") or 0.0)
    check("drift detected after shift", drift == 1.0, {"gauge_or_events": drift, "detected_records": detected_any.strip()})
    def agent_events():
        out = subprocess.run(["docker", "compose", "exec", "-T", "app", "cat", "/evidence/agent_events.jsonl"],
                             cwd=ROOT, capture_output=True, text=True).stdout
        return [json.loads(x) for x in out.splitlines() if x.strip()]

    def gate_decided():
        return any((e["action"], e["outcome"]) in (("PROMOTE", "SERVING"), ("REJECT", "INCUMBENT_KEPT"))
                   and e["event_id"] for e in agent_events())

    # the retrain runs in a worker process; give it time (spawn + MLflow logging), releasing events slowly so
    # a BLOCKED attempt is retried automatically as fresh labeled rows become visible
    for _ in range(12):
        if wait_for(gate_decided, 20, 2):
            break
        release()
    ev = agent_events()
    acts = {(e["action"], e["outcome"]) for e in ev}
    check("RETRAIN_REQUESTED recorded", any(a == "RETRAIN_REQUESTED" for a, _ in acts), sorted(acts)[:40])
    check("retrain attempted (TRAIN STARTED)", ("TRAIN", "STARTED") in acts)
    retr = {o: metric(f'nvda_model_retrains_total{{outcome="{o}"}}') for o in ("promoted", "rejected", "failed")}
    check("retrain finished: TRAIN SUCCEEDED + QUALITY_CHECK", ("TRAIN", "SUCCEEDED") in acts
          and any(a == "QUALITY_CHECK" and e["event_id"] for e in ev for a in [e["action"]]),
          [e["details"] for e in ev if e["action"] == "QUALITY_CHECK" and e["event_id"]][-1:])
    decision = [(e["action"], e["outcome"], e["details"]) for e in ev
                if e["action"] in ("PROMOTE", "REJECT") and e["event_id"]]
    check("gate decision applied automatically (PROMOTE or REJECT) and metric counted",
          bool(decision) and sum(v or 0 for v in retr.values()) >= 1, {"decision": decision[-1:], **retr})
    if decision and decision[-1][0] == "PROMOTE":
        new_v = decision[-1][2]["new_version"]
        release()
        check("promoted model serves the next prediction", mstate()["predictions"][-1]["model_version"] == new_v,
              {"new_version": new_v, "last_payload_model": mstate()["predictions"][-1]["model_version"]})
    # central evidence
    st = mstate()
    check("central evidence delivered incl. DRIFT_CHECK", "DRIFT_CHECK" in st["evidence_actions"],
          {"count": st["evidence_count"], "actions": st["evidence_actions"]})
    # prometheus scrape + status endpoints
    up = httpx.get(f"{PROM}/api/v1/query", params={"query": 'up{job="nvda-app"}'}).json()
    check("prometheus scrapes app", up["data"]["result"][0]["value"][1] == "1")
    q = httpx.get(f"{PROM}/api/v1/query", params={
        "query": "histogram_quantile(0.95, sum(rate(nvda_prediction_latency_seconds_bucket[1h])) by (le))"}).json()
    check("latency p95 query returns data", bool(q["data"]["result"]), q["data"]["result"][:1])
    s = httpx.get(f"{APP}/agent/status").json()
    check("/agent/status populated", s["last_receipt_id"] is not None and s["model_version"], s)
    latest = httpx.get(f"{APP}/prediction/latest").json()
    check("/prediction/latest is exact envelope", latest["roll_no"] == "20I-0830" and len(latest) == 16)
    # FINISHED
    admin("finish")
    check("FINISHED handled, no crash", bool(wait_for(lambda: httpx.get(f"{APP}/agent/status").json()["state"]
                                                      == "FINISHED", 60)))
    time.sleep(8)
    check("outbox drained after FINISHED", (metric("nvda_evidence_outbox_depth") or 0) == 0,
          metric("nvda_evidence_outbox_depth"))
    st = mstate()
    events = st["events"]
    check("zero missed events (one accepted decision per released event)", len(st["predictions"]) == events,
          {"events": events, "predictions": len(st["predictions"])})
    out = ROOT / "evidence" / "verification" / "layer2.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    summary = {"timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "passed": sum(r["pass"] for r in results), "failed": sum(not r["pass"] for r in results),
               "results": results, "mock_final_state": st}
    out.write_text(json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"{summary['passed']} passed, {summary['failed']} failed -> {out}")
    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
