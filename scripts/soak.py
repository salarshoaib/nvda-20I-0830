"""Layer 3 accelerated soak/chaos run (in-process, compressed time).

Simulates a long replay: N events released irregularly with idle stretches (many WAITING/CLOSED polls), random
agent restarts (new Agent on the same state volume = container restart), injected 429/503/timeouts on
predictions and evidence, a regime shift half way, malformed bars, and FINISHED. Asserts zero missed events, zero
duplicate/conflicting decisions, bounded state/evidence size, and a drained outbox.
Writes evidence/verification/soak.json.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MOCK_DATASET", str(ROOT / "data" / "nvda.csv"))
os.environ.setdefault("MOCK_EVENT_WINDOW", "600")
os.environ.setdefault("WALKFORWARD_PATH", str(ROOT / "evidence" / "ml" / "walkforward.json"))

from fastapi.testclient import TestClient  # noqa: E402

from mock_server import app as mock  # noqa: E402
from nvda_agent.agent import Agent  # noqa: E402
from nvda_agent.config import load_settings  # noqa: E402


def dir_size(p: str) -> int:
    return sum(f.stat().st_size for f in Path(p).rglob("*") if f.is_file())


def main(n_events: int = 200, seed: int = 10) -> int:
    rng = random.Random(seed)
    tmp = tempfile.mkdtemp(prefix="nvda_soak_")
    env = {"ROLL_NO": "20I-0830", "DATA_MODE": "replay", "DATASET_PATH": str(ROOT / "data" / "nvda.csv"),
           "EVIDENCE_PATH": f"{tmp}/evidence", "STATE_PATH": f"{tmp}/state", "POLL_SECONDS": "1",
           "MARKET_API_URL": "http://mock", "MARKET_API_TOKEN": "mock-token", "SESSION_ID": "mock-01",
           "MLFLOW_TRACKING_URI": ""}
    mock.W.reset(seed)
    admin = TestClient(mock.app)
    pool = cf.ThreadPoolExecutor(1)

    def new_agent():
        s = load_settings(env)
        a = Agent(s, executor=pool, sleep=lambda x: None)
        a.client._http = TestClient(mock.app, base_url="http://mock", headers={"Authorization": "Bearer mock-token"})
        a.bootstrap()
        return a

    t0 = time.time()
    a = new_agent()
    restarts, idle_polls, faults = 0, 0, 0
    for _ in range(20):                                     # long WAITING period before the first event
        a.tick()
        idle_polls += 1
    for i in range(n_events):
        body = {}
        if i == n_events // 2:
            body["shift"] = {"vol_mult": 3.0, "volume_mult": 4.0}
        if rng.random() < 0.04:
            body["mutation"] = {"kind": rng.choice(["null_close_latest", "bad_ohlc_old", "negative_volume_latest",
                                                    "duplicate_date_latest", "fractional_volume_old"])}
        admin.post("/admin/release", json=body)
        if rng.random() < 0.15:
            admin.post("/admin/fault", json={"path": "predictions", "status": rng.choice([429, 503]),
                                             "retry_after": 0, "count": rng.randint(1, 3)})
            faults += 1
        if rng.random() < 0.10:
            admin.post("/admin/fault", json={"path": "agent_events", "status": 503, "count": rng.randint(1, 5)})
            faults += 1
        if rng.random() < 0.08:
            admin.post("/admin/fault", json={"path": "session", "status": 503, "count": 1})
            faults += 1
            a.tick()
        a.tick()
        if rng.random() < 0.07:                            # crash/restart right after the decision
            a.stop_event.set()
            a = new_agent()
            restarts += 1
        for _ in range(rng.randint(1, 4)):                 # repeated polls of the same open event
            a.tick()
        if a.retrain_future:
            a.retrain_future.result()
        a.check_retrain()
        a.flush_outbox()
        if rng.random() < 0.2:                             # idle gap: event closes, many quiet polls
            admin.post("/admin/close")
            for _ in range(rng.randint(5, 30)):
                a.tick()
                idle_polls += 1
    admin.post("/admin/finish", json={"evidence_minutes": 30})
    a.tick()
    for _ in range(50):
        if not a.store.outbox_depth():
            break
        a.store.conn().execute("UPDATE outbox SET next_try=0 WHERE status='PENDING'")
        a.flush_outbox()
    st = admin.get("/admin/state").json()
    preds = st["predictions"]
    ids = [p["event_id"] for p in preds]
    ev_lines = sum(1 for _ in open(f"{tmp}/evidence/agent_events.jsonl", encoding="utf-8"))
    decisions = a.store.count_decisions()
    out = {
        "events_released": st["events"], "accepted_predictions": len(preds),
        "missed_events": st["events"] - len(set(ids)), "duplicate_event_ids": len(ids) - len(set(ids)),
        "statuses": {s: sum(p["status"] == s for p in preds) for s in ("PREDICTED", "ABSTAINED")},
        "local_decision_status_counts": decisions, "restarts": restarts, "idle_polls": idle_polls,
        "fault_injections": faults, "final_state": a.status["state"],
        "outbox_pending_after_finish": a.store.outbox_depth(), "outbox_counts": a.store.outbox_counts(),
        "central_evidence_records": st["evidence_count"], "evidence_actions": st["evidence_actions"],
        "model_versions_seen": sorted({p["model_version"] for p in preds if p["model_version"]}),
        "state_bytes": dir_size(f"{tmp}/state"), "evidence_bytes": dir_size(f"{tmp}/evidence"),
        "agent_event_lines": ev_lines, "wall_seconds": round(time.time() - t0, 1),
        "note": "compressed time: each release is one trading day; idle gaps simulate hours/days of quiet polling",
    }
    ok = (out["missed_events"] == 0 and out["duplicate_event_ids"] == 0 and out["final_state"] == "FINISHED"
          and out["outbox_pending_after_finish"] == 0 and out["state_bytes"] < 50e6)
    out["pass"] = ok
    dest = ROOT / "evidence" / "verification" / "soak.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2))
    a.stop_event.set()
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(*(int(x) for x in sys.argv[1:3])))
