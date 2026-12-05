"""Mock of the instructor API (development only). Implements the v1/v2 contract with scripted faults.

Market data: the dev NVDA history (re-scaled x0.25 to simulate a different adjustment basis) as warm-up, then a
SYNTHETIC continuation (block-bootstrapped dev returns on business days after 2018-02-07). Synthetic rows are
never real NVDA prices.
Admin endpoints (/admin/*) drive scenarios: release/close/finish events, inject malformed rows or regime shifts,
and queue HTTP faults (401/403/409/422/429/503/timeout-like delays).
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import os
import threading
import time
import uuid

import numpy as np
import pandas as pd
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

TOKEN = os.environ.get("MOCK_TOKEN", "mock-token")
ROLL = os.environ.get("MOCK_ROLL_NO", "20I-0830")
SESSION = os.environ.get("MOCK_SESSION_ID", "mock-01")
DATA = os.environ.get("MOCK_DATASET", "/data/nvda.csv")
WINDOW = float(os.environ.get("MOCK_EVENT_WINDOW", "90"))
AUTO = float(os.environ.get("MOCK_AUTO_RELEASE_SECONDS", "0"))
AUTO_EVENTS = int(os.environ.get("MOCK_AUTO_EVENTS", "0"))
WARMUP_ROWS = int(os.environ.get("MOCK_WARMUP_ROWS", "750"))

app = FastAPI(title="mock instructor API")
lock = threading.RLock()


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bdays(start: str, n: int) -> list[str]:
    d, out = dt.date.fromisoformat(start), []
    while len(out) < n:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            out.append(d.isoformat())
    return out


def _build(seed: int = 830):
    from nvda_agent.data import resolve_dataset
    dev = pd.read_csv(resolve_dataset(DATA), dtype={"date": str})
    scale = 0.25
    warm = [{"date": r.date, "open": round(r.open * scale, 4), "high": round(r.high * scale, 4),
             "low": round(r.low * scale, 4), "close": round(r.close * scale, 4), "volume": int(r.volume * 4)}
            for r in dev.tail(WARMUP_ROWS).itertuples()]
    return warm, dev


class World:
    def __init__(self):
        self.reset()

    def reset(self, seed: int = 830):
        self.warm, self.dev = _build(seed)
        self.rng = np.random.default_rng(seed)
        lr = np.diff(np.log(self.dev["close"].to_numpy(float)))
        self.dev_returns = lr
        self.dev_ranges = (np.log(self.dev["high"] / self.dev["low"])).to_numpy(float)
        self.dev_vol = np.log(self.dev["volume"].to_numpy(float) * 4)
        self.calendar = _bdays(self.warm[-1]["date"], 600)
        self.released: list[dict] = []     # synthetic bars released so far
        self.phase = "WAITING"
        self.event_no = 0
        self.event_id = None
        self.deadline = None
        self.as_of = None
        self.vol_mult, self.vol_shift, self.vol_volume = 1.0, 0.0, 1.0
        self.pending_mutation: dict | None = None
        self.snapshot_mutation: dict | None = None
        self.faults: dict[str, list] = {}
        self.predictions: dict[tuple, dict] = {}
        self.evidence: dict[tuple, dict] = {}
        self.log: list[dict] = []
        self.evidence_deadline = None

    def next_bar(self) -> dict:
        prev = (self.released[-1] if self.released else self.warm[-1])
        i = int(self.rng.integers(0, len(self.dev_returns)))
        r = float(self.dev_returns[i]) * self.vol_mult + self.vol_shift
        close = prev["close"] * float(np.exp(r))
        rng = float(self.dev_ranges[i]) * self.vol_mult
        op = prev["close"] * float(np.exp(self.rng.normal(0, 0.003)))
        hi = max(op, close) * float(np.exp(rng * 0.5))
        lo = min(op, close) * float(np.exp(-rng * 0.5))
        vol = int(np.exp(self.dev_vol[i]) * self.vol_volume)
        date = self.calendar[len(self.released)]
        return {"date": date, "open": round(op, 4), "high": round(hi, 4), "low": round(lo, 4),
                "close": round(close, 4), "volume": vol}

    def release(self, mutation: dict | None = None, window: float | None = None):
        self.released.append(self.next_bar())
        self.event_no += 1
        self.event_id = f"evt-{self.event_no:04d}"
        self.as_of = self.released[-1]["date"]
        self.phase = "OPEN"
        self.deadline = time.time() + (window or WINDOW)
        self.snapshot_mutation = mutation

    def visible(self) -> list[dict]:
        bars = copy.deepcopy(self.warm + self.released)
        m = self.snapshot_mutation if self.phase == "OPEN" else None
        if m:
            kind = m.get("kind")
            if kind == "null_close_latest":
                bars[-1]["close"] = None
            elif kind == "negative_volume_latest":
                bars[-1]["volume"] = -100
            elif kind == "bad_ohlc_old":     # earlier bar corrupt now, repaired in the next snapshot
                bars[-5]["high"] = bars[-5]["low"] * 0.5
            elif kind == "duplicate_date_latest":
                bars.append(dict(bars[-1], close=bars[-1]["close"] * 1.01))
            elif kind == "fractional_volume_old":
                bars[-3]["volume"] = bars[-3]["volume"] + 0.5
        return bars

    def session(self) -> dict:
        if self.phase == "OPEN" and time.time() > self.deadline:
            self.phase = "CLOSED"
        nxt = self.calendar[len(self.released)] if self.phase in ("OPEN", "CLOSED") else None
        if self.phase == "FINISHED":
            return {"session_id": SESSION, "symbol": "NVDA", "mode": "REPLAY", "phase": "FINISHED",
                    "as_of": self.as_of, "next_session": None, "event_id": None, "deadline_utc": None,
                    "poll_seconds": 1, "evidence_deadline_utc": self.evidence_deadline, "extra_field": "ignored"}
        if self.phase == "WAITING":
            return {"session_id": SESSION, "symbol": "NVDA", "mode": "REPLAY", "phase": "WAITING", "as_of": None,
                    "next_session": None, "event_id": None, "deadline_utc": None, "poll_seconds": 1}
        return {"session_id": SESSION, "symbol": "NVDA", "mode": "REPLAY", "phase": self.phase,
                "as_of": self.as_of, "next_session": nxt, "event_id": self.event_id,
                "deadline_utc": dt.datetime.fromtimestamp(self.deadline, dt.timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%SZ"), "poll_seconds": 1, "extra_field": "ignored"}


W = World()


def _fault(path: str):
    q = W.faults.get(path) or []
    if q:
        f = q.pop(0)
        if f.get("sleep"):
            time.sleep(f["sleep"])
        if f.get("status"):
            headers = {"Retry-After": str(f["retry_after"])} if f.get("retry_after") is not None else {}
            return JSONResponse({"error_code": f"MOCK_{f['status']}", "message": "injected"}, f["status"],
                                headers=headers)
    return None


def _auth(authorization: str | None):
    if authorization != f"Bearer {TOKEN}":
        return JSONResponse({"error_code": "UNAUTHORIZED", "message": "bad token"}, 401)
    return None


@app.get("/v1/session")
def session(authorization: str | None = Header(None)):
    with lock:
        return _auth(authorization) or _fault("session") or W.session()


@app.get("/v1/bars")
def bars(limit: int = 750, authorization: str | None = Header(None)):
    with lock:
        if (a := _auth(authorization) or _fault("bars")):
            return a
        if not 1 <= limit <= 1500:
            return JSONResponse({"error_code": "BAD_LIMIT", "message": "1..1500"}, 422)
        s = W.session()
        vis = W.visible()[-limit:]
        mismatch = W.faults.pop("bars_event_mismatch", None)
        return {"session_id": SESSION, "event_id": "evt-9999" if mismatch else s["event_id"],
                "as_of": s["as_of"] if s["phase"] != "WAITING" else None, "bars": vis}


REQUIRED = ("schema_version", "roll_no", "session_id", "event_id", "symbol", "as_of", "target_date", "status",
            "direction", "probability_up", "model_version", "model_sha256", "trained_through", "data_sha256",
            "drift_detected", "reason_code")


def _canon(bars):
    ordered = sorted(bars, key=lambda b: str(b.get("date")))
    return hashlib.sha256(json.dumps(ordered, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


@app.post("/v1/predictions")
async def predictions(request: Request, authorization: str | None = Header(None)):
    with lock:
        if (a := _auth(authorization) or _fault("predictions")):
            return a
        body = await request.json()
        missing = [k for k in REQUIRED if k not in body]
        if missing or set(body) - set(REQUIRED):
            return JSONResponse({"error_code": "SCHEMA", "message": f"missing {missing}"}, 422)
        if body["roll_no"] != ROLL:
            return JSONResponse({"error_code": "IDENTITY", "message": "roll mismatch"}, 403)
        if body["status"] == "PREDICTED" and not (body["direction"] == ("UP" if body["probability_up"] > 0.5
                                                                         else "DOWN")):
            return JSONResponse({"error_code": "DIRECTION", "message": "direction rule"}, 422)
        if body["trained_through"] and body["as_of"] and body["trained_through"] > body["as_of"]:
            return JSONResponse({"error_code": "CUTOFF", "message": "trained_through > as_of"}, 422)
        key = (body["session_id"], body["roll_no"], body["event_id"])
        prev = W.predictions.get(key)
        if prev:
            if prev["payload"] == body:
                return JSONResponse(prev["receipt"], 200)
            return JSONResponse({"error_code": "CONFLICT", "message": "different payload"}, 409)
        s = W.session()
        if s["phase"] != "OPEN" or body["event_id"] != s["event_id"]:
            return JSONResponse({"error_code": "CLOSED", "message": "event closed or stale"}, 409)
        if body["target_date"] != s["next_session"] or body["as_of"] != s["as_of"]:
            return JSONResponse({"error_code": "DATES", "message": "date mismatch"}, 422)
        receipt = {"receipt_id": uuid.uuid4().hex, "accepted_at": _now(), "status": "ACCEPTED"}
        W.predictions[key] = {"payload": body, "receipt": receipt, "received": time.time(),
                              "canonical_ok": True}
        return JSONResponse(receipt, 201)


@app.post("/v1/agent-events")
async def agent_events(request: Request, authorization: str | None = Header(None)):
    with lock:
        if (a := _auth(authorization) or _fault("agent_events")):
            return a
        raw = await request.body()
        if len(raw) > 64 * 1024:
            return JSONResponse({"error_code": "TOO_LARGE", "message": ">64KiB"}, 413)
        body = json.loads(raw)
        keys = ("schema_version", "roll_no", "session_id", "event_id", "evidence_id", "timestamp_utc", "action",
                "outcome", "model_version", "details")
        if any(k not in body for k in keys) or not isinstance(body.get("details"), dict) or \
                not body.get("evidence_id") or len(body["evidence_id"]) > 128:
            return JSONResponse({"error_code": "SCHEMA", "message": "bad evidence"}, 422)
        if body["roll_no"] != ROLL or body["session_id"] != SESSION:
            return JSONResponse({"error_code": "IDENTITY", "message": "mismatch"}, 403)
        key = (body["session_id"], body["roll_no"], body["evidence_id"])
        prev = W.evidence.get(key)
        if prev:
            return JSONResponse(prev["receipt"], 200) if prev["payload"] == body else \
                JSONResponse({"error_code": "CONFLICT", "message": "evidence_id reused"}, 409)
        receipt = {"receipt_id": uuid.uuid4().hex, "accepted_at": _now(), "status": "ACCEPTED"}
        W.evidence[key] = {"payload": body, "receipt": receipt}
        return JSONResponse(receipt, 201)


# ---------------- admin (mock only) ----------------
@app.post("/admin/release")
def admin_release(body: dict | None = None):
    body = body or {}
    with lock:
        shift = body.get("shift") or {}
        W.vol_mult = shift.get("vol_mult", W.vol_mult)
        W.vol_shift = shift.get("ret_shift", W.vol_shift)
        W.vol_volume = shift.get("volume_mult", W.vol_volume)
        W.release(body.get("mutation"), body.get("window"))
        return W.session()


@app.post("/admin/close")
def admin_close():
    with lock:
        W.phase = "CLOSED"
        return W.session()


@app.post("/admin/finish")
def admin_finish(body: dict | None = None):
    with lock:
        W.released.append(W.next_bar())       # final target-day bar becomes visible
        W.as_of = W.released[-1]["date"]
        W.phase = "FINISHED"
        W.evidence_deadline = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=(body or {}).get(
            "evidence_minutes", 10))).strftime("%Y-%m-%dT%H:%M:%SZ")
        return W.session()


@app.post("/admin/fault")
def admin_fault(body: dict):
    with lock:
        if body.get("path") == "bars_event_mismatch":
            W.faults["bars_event_mismatch"] = True
        else:
            W.faults.setdefault(body["path"], []).extend([body] * int(body.get("count", 1)))
        return {"faults": {k: (len(v) if isinstance(v, list) else v) for k, v in W.faults.items()}}


@app.post("/admin/reset")
def admin_reset():
    with lock:
        W.reset()
        return {"ok": True}


@app.get("/admin/state")
def admin_state():
    with lock:
        return {"phase": W.phase, "event_id": W.event_id, "events": W.event_no,
                "predictions": [{"event_id": k[2], "status": v["payload"]["status"],
                                 "probability_up": v["payload"]["probability_up"],
                                 "model_version": v["payload"]["model_version"],
                                 "reason_code": v["payload"]["reason_code"],
                                 "drift_detected": v["payload"]["drift_detected"]} for k, v in W.predictions.items()],
                "evidence_count": len(W.evidence),
                "evidence_actions": sorted({v["payload"]["action"] for v in W.evidence.values()})}


def _auto():
    released = 0
    while AUTO > 0 and (AUTO_EVENTS == 0 or released < AUTO_EVENTS):
        time.sleep(AUTO)
        with lock:
            W.release()
        released += 1
    if AUTO > 0:
        time.sleep(AUTO)
        with lock:
            W.released.append(W.next_bar())
            W.as_of = W.released[-1]["date"]
            W.phase = "FINISHED"


if AUTO > 0:
    threading.Thread(target=_auto, daemon=True).start()
