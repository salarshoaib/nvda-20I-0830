"""Operational agent: a deterministic decision policy over tools, with persisted traces.

Tools (actions): FETCH, VALIDATE, DRIFT_CHECK, RETRAIN_REQUESTED, TRAIN, QUALITY_CHECK, PROMOTE, REJECT, PREDICT,
SUBMIT, ABSTAIN, ERROR. States: see metrics.STATES and README "Agent states".
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import logging
import multiprocessing as mp
import os
import random
import threading
import time

import numpy as np
import pandas as pd

from . import metrics as M
from .client import MarketClient
from .config import Settings
from .contract import abstained, predicted
from .data import file_sha256, try_canonical_sha256, validate_bars
from .drift import data_drift, performance_drift
from .evidence import Evidence, utcnow
from .features import FEATURES, base_rate_now, make_features
from .registry import Registry
from .store import Store
from .trainer import initial_training, mlflow_tag_run, retrain_job

log = logging.getLogger("nvda_agent")
MAX_EVIDENCE_BYTES = 60 * 1024
BASELINE_VERSION = "baseline-prior-v1"


def parse_ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _jsonable(obj):
    return json.loads(json.dumps(obj, default=lambda o: o.item() if hasattr(o, "item") else str(o)))


class Agent:
    def __init__(self, settings: Settings, transport=None, executor: cf.Executor | None = None,
                 sleep=time.sleep):
        self.s = settings
        self.policy = settings.policy
        self.sleep = sleep
        self.stop_event = threading.Event()
        self.store = Store(os.path.join(settings.state_path, "agent.db"))
        self.registry = Registry(settings.state_path)
        self.evidence = Evidence(settings.evidence_path, settings.roll_no, (settings.market_api_token,))
        self.client = MarketClient(settings.market_api_url, settings.market_api_token, transport=transport) \
            if settings.replay else None
        self.executor = executor
        self.retrain_future: cf.Future | None = None
        self.retrain_trigger: dict | None = None
        self.status = self.store.get("status") or {
            "roll_no": settings.roll_no, "last_event_id": None, "state": "STARTING", "last_action": None,
            "model_version": None, "drift_detected": False, "last_receipt_id": None}
        self.status["roll_no"] = settings.roll_no
        self.ready = False
        self.ready_error: str | None = None
        self.data_version = self._data_version()
        M.init_series()
        M.CONFIG_OK.set(1)

    # ------------------------------------------------------------------ helpers
    def _data_version(self) -> str:
        try:
            return "nvda.csv@" + file_sha256(self.s.dataset_path)[:12]
        except OSError:
            return "unavailable"

    def _set(self, **kw) -> None:
        self.status.update(kw)
        if "state" in kw:
            M.set_state(kw["state"])
        self.store.put("status", self.status)

    def record(self, action: str, outcome: str, details: dict, event_id: str | None = None,
               central: bool = True) -> None:
        """Local trace always; central evidence (outbox) in replay mode."""
        _, entry = self.registry.serving()
        mv = entry["version"] if entry else None
        details = _jsonable(details)
        rec = self.evidence.agent_event(self.s.session_id or None, event_id, action, outcome, mv, details)
        self._set(last_action=action)
        if self.s.replay and central:
            n = int(self.store.get("evidence_seq", 0)) + 1
            self.store.put("evidence_seq", n)
            eid = f"{event_id or 'session'}-{action.lower()}-{n}"[:128]
            payload = {"schema_version": "1.0", "roll_no": self.s.roll_no, "session_id": self.s.session_id,
                       "event_id": event_id, "evidence_id": eid, "timestamp_utc": rec["timestamp_utc"],
                       "action": action, "outcome": outcome, "model_version": mv, "details": details}
            if len(json.dumps(payload).encode()) > MAX_EVIDENCE_BYTES:
                payload["details"] = {"truncated": True, "local_trace": "agent_events.jsonl",
                                      "summary": {k: details[k] for k in list(details)[:10]
                                                  if len(json.dumps(details[k])) < 2000}}
            self.store.outbox_add(eid, self.s.session_id, payload)
            M.OUTBOX.set(self.store.outbox_depth())

    # ------------------------------------------------------------------ model bootstrap
    def bootstrap(self) -> None:
        model, entry = self.registry.load_current()
        if model is None:
            self._set(state="STARTING", last_action="TRAIN")
            res = initial_training(self.s.dataset_path, self.s.state_path, self.s.mlflow_tracking_uri,
                                   self.data_version)
            self.record("TRAIN", "SUCCEEDED", {k: res[k] for k in ("train_rows", "seconds", "data_sha256",
                                                                  "data_version", "mlflow_run_id", "oos_holdout")}
                        | {"trigger": "initial", "trained_through": res["candidate"]["trained_through"],
                           "candidate_sha256": res["candidate"]["sha256"]}, central=False)
            oos = res["oos_holdout"]
            passed = bool(oos) and oos["brier"] <= oos["baseline_brier"] + self.policy.gate_max_baseline_excess
            self.record("QUALITY_CHECK", "PASSED" if passed else "FAILED_BASELINE_FALLBACK",
                        {"rule": "initial model: walk-forward holdout Brier <= baseline + max_baseline_excess",
                         "holdout_brier": oos.get("brier"), "baseline_brier": oos.get("baseline_brier"),
                         "max_baseline_excess": self.policy.gate_max_baseline_excess}, central=False)
            if passed:
                entry = self.registry.promote(res["candidate"], "initial", {"mlflow_run_id": res["mlflow_run_id"],
                                                                         "data_version": self.data_version})
                mlflow_tag_run(self.s.mlflow_tracking_uri, res["mlflow_run_id"],
                               {"stage": "production", "model_version": entry["version"]})
                self.record("PROMOTE", "SERVING", {"new_version": entry["version"], "new_sha256": entry["sha256"],
                                                   "old_version": None, "serving_confirmed":
                                                   self.registry.serving()[1]["version"] == entry["version"]},
                            central=False)
                self.write_manifest(entry, res)
            model, entry = self.registry.serving()
        if entry:
            self._set(model_version=entry["version"])
            M.MODEL_INFO.info({"version": entry["version"], "sha256": entry["sha256"],
                               "trained_through": str(entry["trained_through"])})
        self.ready = True

    def write_manifest(self, entry: dict, res: dict | None = None) -> None:
        prev = {}
        path = os.path.join(self.s.evidence_path, "model_manifest.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                prev = json.load(f)
        manifest = {
            "model_path": os.path.relpath(entry["path"], self.s.state_path).replace("\\", "/"),
            "model_version": entry["version"], "model_sha256": entry["sha256"],
            "training_cutoff": entry["trained_through"],
            "dataset": os.path.basename(self.s.dataset_path),
            "dataset_sha256": (res or {}).get("data_sha256") or prev.get("dataset_sha256"),
            "data_version": entry.get("data_version") or (res or {}).get("data_version"),
            "dvc_revision": "data-v1 (data/nvda.csv.dvc)",
            "mlflow_run_id": entry.get("mlflow_run_id"),
            "validation_metrics": (res or {}).get("oos_holdout") or entry.get("gate") or prev.get("validation_metrics"),
            "promoted_at_utc": utcnow(), "previous_version": entry.get("previous"),
            "fallbacks": {"last_known_good": entry.get("previous"), "baseline": BASELINE_VERSION},
        }
        self.evidence.write_json("model_manifest.json", manifest)

    # ------------------------------------------------------------------ main loop
    def run(self) -> None:
        try:
            self.bootstrap()
        except Exception as exc:  # noqa: BLE001
            log.exception("bootstrap failed")
            self.ready_error = f"bootstrap failed: {exc}"
            self.record("ERROR", "BOOTSTRAP_FAILED", {"error": str(exc)[:500]}, central=False)
        if not self.s.replay:
            self._set(state="OFFLINE_READY")
            while not self.stop_event.is_set():
                M.HEARTBEAT.set(time.time())
                self.stop_event.wait(5)
            return
        threading.Thread(target=self.outbox_loop, name="outbox", daemon=True).start()
        backoff = 1.0
        while not self.stop_event.is_set():
            M.HEARTBEAT.set(time.time())
            try:
                wait = self.tick()
                backoff = 1.0
            except Exception as exc:  # noqa: BLE001 - never crash the listener
                log.exception("tick failed")
                self.record("ERROR", "LOOP_EXCEPTION", {"error": str(exc)[:500]}, self.status.get("last_event_id"))
                self._set(state="BACKOFF")
                wait = backoff = min(60.0, backoff * 2)
            self.stop_event.wait(wait)

    def tick(self) -> float:
        """One poll of the session. Returns seconds to wait before the next poll."""
        self.check_retrain()
        r = self.client.session()
        poll = self.s.poll_seconds
        if r.status != 200 or not r.body:
            self._set(state="BACKOFF")
            if r.status in (401, 403):
                self.record("ERROR", f"SESSION_HTTP_{r.status}", {"error": r.error, "hint": "check token/roll/session"},
                            central=False)
                return 30.0
            if r.retry_after is not None:                      # never earlier than the server asked
                return max(poll, r.retry_after) * (1.0 + 0.2 * random.random())
            return min(30.0, poll * 2) * (0.8 + 0.4 * random.random())
        s = r.body
        try:
            poll = float(s.get("poll_seconds") or self.s.poll_seconds)
        except (TypeError, ValueError):
            poll = self.s.poll_seconds
        poll = min(max(poll, 0.5), 60.0)
        if s.get("session_id") and s.get("session_id") != self.s.session_id:
            self.record("ERROR", "SESSION_MISMATCH", {"configured": self.s.session_id,
                                                       "server": s.get("session_id")}, central=False)
            self._set(state="BACKOFF")
            return max(poll, 10.0)
        if s.get("evidence_deadline_utc"):
            self.store.put("evidence_deadline_utc", s["evidence_deadline_utc"])
        phase = s.get("phase")
        if phase == "WAITING":
            self._set(state="WAITING")
            return max(poll, self.warmup(s) or 0.0)
        elif phase == "OPEN" and s.get("event_id"):
            return max(poll, self.handle_open(s) or 0.0)
        elif phase == "CLOSED":
            self._set(state="CLOSED")
            self.recover_closed(s)
        elif phase == "FINISHED":
            self.handle_finished(s)
            return max(poll, 300.0)  # prediction polling stopped; slow liveness poll only, outbox keeps draining
        return poll

    # ------------------------------------------------------------------ phases
    def warmup(self, s: dict) -> float | None:
        """Returns a minimum wait (Retry-After) when the server rate-limited the bars request."""
        if self.store.get(f"warmup_done:{self.s.session_id}"):
            return None
        r = self.client.bars(self.s.bars_limit)
        if r.status != 200 or not isinstance(r.body, dict):
            return r.retry_after
        path = self.evidence.archive_snapshot(self.s.session_id, None, r.raw)
        rep = validate_bars(r.body.get("bars"))
        self._absorb(rep, r.body.get("bars"), None)
        self.store.put(f"warmup_done:{self.s.session_id}", True)
        self.record("FETCH", "WARMUP", {"rows": rep.n_rows, "valid_rows": int(len(rep.valid)),
                                        "invalid_rows": rep.n_invalid, "snapshot": path}, None)
        return None

    def recover_closed(self, s: dict) -> None:
        eid = self.status.get("last_event_id")
        d = self.store.get_decision(self.s.session_id, eid) if eid else None
        # one identical retry after close: recovers the receipt if an earlier attempt was accepted but its
        # response was lost (PENDING after a crash, or EXPIRED after a timed-out final attempt)
        if d and d["status"] in ("PENDING", "EXPIRED") and not self.store.get(f"closed_retry:{eid}"):
            self.store.put(f"closed_retry:{eid}", True)
            self._post(d, closed=True)

    def handle_finished(self, s: dict) -> None:
        if self.status.get("state") != "FINISHED":
            r = self.client.bars(self.s.bars_limit)
            if r.status == 200 and isinstance(r.body, dict):
                path = self.evidence.archive_snapshot(self.s.session_id, "final", r.raw)
                rep = validate_bars(r.body.get("bars"))
                self._absorb(rep, r.body.get("bars"), None)
                settled = self.settle_labels()
                self.record("FETCH", "FINAL_SNAPSHOT", {"snapshot": path, "labels_settled": settled,
                                                       "as_of": s.get("as_of")}, None)
            self.write_session_summary()
            self._set(state="FINISHED")

    def handle_open(self, s: dict) -> float | None:
        """Returns a minimum wait (Retry-After) when the bars request was rate-limited, else None."""
        eid = s["event_id"]
        existing = self.store.get_decision(self.s.session_id, eid)
        if existing:
            if existing["status"] == "PENDING":
                self._post(existing)
            return None
        t0 = time.perf_counter()
        self._set(state="PROCESSING", last_event_id=eid)
        r = self.client.bars(self.s.bars_limit)
        if r.status != 200 or not isinstance(r.body, dict):
            self.record("FETCH", f"FAILED_{r.status}", {"error": r.error, "retry_after": r.retry_after}, eid,
                        central=False)
            return r.retry_after
        b = r.body
        if (b.get("session_id"), b.get("event_id"), b.get("as_of")) != (s.get("session_id"), eid, s.get("as_of")):
            self.record("FETCH", "EVENT_MISMATCH_DISCARDED",
                        {"session": [s.get("session_id"), eid, s.get("as_of")],
                         "bars": [b.get("session_id"), b.get("event_id"), b.get("as_of")]}, eid, central=False)
            return None
        snap = self.evidence.archive_snapshot(self.s.session_id, eid, r.raw)
        self.record("FETCH", "OK", {"rows": len(b.get("bars") or []) if isinstance(b.get("bars"), list) else None,
                                    "snapshot": snap, "as_of": s.get("as_of")}, eid, central=False)
        payload, info = self.decide(s, b.get("bars"), snap)
        if not self.store.insert_decision(self.s.session_id, eid, s.get("as_of"), s.get("next_session"),
                                          s.get("deadline_utc"), payload):
            return None
        self.store.add_forecast(self.s.session_id, eid, s.get("as_of"), s.get("next_session"),
                                payload["probability_up"], info.get("base"), payload["status"])
        self._post(self.store.get_decision(self.s.session_id, eid))
        M.LATENCY.observe(time.perf_counter() - t0)
        M.LAST_EVENT.set(time.time())
        return None

    # ------------------------------------------------------------------ decision
    def _absorb(self, rep, raw_bars, event_id) -> list[dict]:
        """Latest snapshot is authoritative for the dates it covers; invalid dates are removed from history."""
        new_issues = []
        for issue in rep.issues:
            key = f"{issue.get('date')}|{json.dumps(issue.get('row'), sort_keys=True, default=str)}"
            if not self.store.seen_validation(self.s.session_id or "offline", key):
                new_issues.append(issue)
        if new_issues:
            M.VALIDATION_FAILURES.inc(len(new_issues))
        if len(rep.valid):
            self.store.upsert_bars(self.s.session_id, rep.valid.to_dict("records"), event_id)
        bad_dates = sorted({i["date"] for i in rep.issues if i.get("date")})
        valid_dates = set(rep.valid["date"]) if len(rep.valid) else set()
        self.store.delete_bars(self.s.session_id, [d for d in bad_dates if d not in valid_dates])
        return new_issues

    def history(self, as_of: str | None) -> pd.DataFrame:
        h = pd.DataFrame(self.store.bars(self.s.session_id))
        if len(h) and as_of:
            h = h[h["date"] <= as_of]
        return h.reset_index(drop=True)

    def settle_labels(self) -> int:
        h = self.history(None)
        if not len(h):
            return 0
        close = dict(zip(h["date"], h["close"], strict=True))
        n = 0
        for f in self.store.unmatured(self.s.session_id):
            if f["as_of"] in close and f["target_date"] in close:
                y = 1.0 if close[f["target_date"]] > close[f["as_of"]] else 0.0
                self.store.set_outcome(self.s.session_id, f["event_id"], y)
                M.MATURED.inc()
                n += 1
        rows = [r for r in self.store.matured_rows(self.s.session_id) if r["p"] is not None]
        if rows:
            w = rows[-self.policy.perf_window:]
            M.ROLLING_BRIER.labels(predictor="model").set(np.mean([(r["p"] - r["y"]) ** 2 for r in w]))
            M.ROLLING_BRIER.labels(predictor="baseline").set(np.mean([(r["base"] - r["y"]) ** 2 for r in w]))
        return n

    def decide(self, s: dict, bars, snapshot: str) -> tuple[dict, dict]:
        eid, as_of, target = s["event_id"], s.get("as_of"), s.get("next_session")
        self.store.put("events_processed", int(self.store.get("events_processed", 0)) + 1)
        data_sha = try_canonical_sha256(bars)
        rep = validate_bars(bars)
        new_issues = self._absorb(rep, bars, eid)
        if rep.issues:
            self.record("VALIDATE", "INVALID_ROWS", {"summary": rep.summary(), "new_issues": new_issues[:20],
                                                     "snapshot": snapshot}, eid)
        else:
            self.record("VALIDATE", "OK", {"summary": rep.summary()}, eid, central=False)
        settled = self.settle_labels()
        hist = self.history(as_of)
        latest_ok = bool(len(rep.valid)) and rep.valid["date"].iloc[-1] == as_of and \
            not any(i.get("date") == as_of for i in rep.issues)
        # ---- drift (data + performance), malformed rows excluded ----
        dd = data_drift(hist, self.policy) if len(hist) else {"evaluated": False, "detected": False, "triggers": []}
        matured = [{"p": r["p"], "base": r["base"], "y": r["y"]}
                   for r in self.store.matured_rows(self.s.session_id) if r["p"] is not None]
        pd_ = performance_drift(matured, self.policy)
        detected = bool(dd.get("detected") or pd_.get("detected"))
        for k in ("ks_p", "vol_ratio", "mean_z", "volume_z"):
            if dd.get(k) is not None:
                M.DRIFT_STAT.labels(statistic=k).set(dd[k])
        if pd_.get("excess") is not None:
            M.DRIFT_STAT.labels(statistic="perf_excess").set(pd_["excess"])
        M.DRIFT.set(1 if detected else 0)
        actionable = self._actionable(detected)
        self.record("DRIFT_CHECK", "DETECTED" if detected else ("CLEAR" if dd.get("evaluated") else "INSUFFICIENT"),
                    {"data": dd, "performance": pd_, "actionable_new_alert": actionable,
                     "labels_settled_this_event": settled, "history_rows": int(len(hist))}, eid)
        self._set(drift_detected=detected)
        if actionable:
            self.request_retrain(eid, dd, pd_)
        self.maybe_start_retrain(eid)
        # ---- decision ----
        model, entry = self.registry.serving()
        base = base_rate_now(hist["close"].to_numpy() if len(hist) else [], self.policy.baseline_window,
                             self.policy.prob_clip_lo, self.policy.prob_clip_hi)
        common = dict(roll_no=self.s.roll_no, session_id=self.s.session_id, event_id=eid, as_of=as_of,
                      target_date=target, drift_detected=detected)
        if not latest_ok or data_sha is None:
            payload = abstained(**common, reason_code="INVALID_DATA",
                                model_version=entry["version"] if entry else None,
                                model_sha256=entry["sha256"] if entry else None,
                                trained_through=entry["trained_through"] if entry and
                                as_of and entry["trained_through"] <= as_of else None, data_sha256=data_sha)
            self.record("ABSTAIN", "INVALID_DATA", {"reason": "as_of bar missing or invalid in snapshot",
                                                    "as_of": as_of, "issues": rep.summary()}, eid)
            return payload, {"base": None}
        use_model, why = model is not None, "model"
        if entry and entry["trained_through"] > as_of:
            use_model, why = False, "model trained beyond as_of"
        feats = make_features(hist).iloc[[-1]] if len(hist) >= self.policy.min_feature_bars else None
        if feats is None or feats[FEATURES].isna().any(axis=None):
            use_model, why = False, "insufficient history for features"
        if dd.get("unsafe"):
            use_model, why = False, "extreme volatility drift: base-rate safe mode"
        if use_model:
            p = float(model.predict_proba(feats, base)[0])
            mv, msha, tt = entry["version"], entry["sha256"], entry["trained_through"]
        else:
            p, mv, msha, tt = base, BASELINE_VERSION, self.registry.baseline_sha, as_of
        payload = predicted(**common, probability_up=p, model_version=mv, model_sha256=msha, trained_through=tt,
                            data_sha256=data_sha)
        M.LAST_PROB.set(p)
        self.record("PREDICT", "OK", {"probability_up": p, "base_rate": base, "predictor": why if not use_model
                                      else "model", "model_version": mv, "trained_through": tt}, eid)
        return payload, {"base": base}

    def _actionable(self, detected: bool) -> bool:
        st = self.store.get("alert_state") or {"active": False, "events_since_alert": 10 ** 6}
        st["events_since_alert"] = st["events_since_alert"] + 1
        new = detected and (not st["active"] or st["events_since_alert"] >= self.policy.alert_cooldown_events)
        if new:
            st["events_since_alert"] = 0
        st["active"] = detected
        self.store.put("alert_state", st)
        return new

    # ------------------------------------------------------------------ retraining
    def request_retrain(self, eid: str, dd: dict, pd_: dict) -> None:
        n = int(self.store.get("evidence_seq", 0)) + 1
        trigger = {"evidence_id": f"{eid}-drift_check-{n - 1}", "event_id": eid,
                   "data_triggers": dd.get("triggers"), "performance_detected": pd_.get("detected"),
                   "data_version": f"{self.s.session_id}:{eid}", "requested_at": utcnow()}
        self.store.put("retrain_pending", trigger)
        self.record("RETRAIN_REQUESTED", "QUEUED", trigger, eid)

    def maybe_start_retrain(self, eid: str) -> None:
        trigger = self.store.get("retrain_pending")
        if not trigger or (self.retrain_future and not self.retrain_future.done()):
            return
        count = int(self.store.get("events_processed", 0))
        last = self.store.get("last_retrain_event_count")
        if last is not None and count - last < self.policy.retrain_min_events_between:
            M.RETRAIN_REQUESTS.labels(result="debounced").inc()
            return
        self.store.put("last_retrain_event_count", count)
        api_bars = self.store.bars(self.s.session_id)
        _, inc = self.registry.serving()
        if self.executor is None:
            self.executor = cf.ProcessPoolExecutor(max_workers=1, mp_context=mp.get_context("spawn"))
        self.retrain_trigger = trigger | {"started_event": eid}
        self.retrain_future = self.executor.submit(
            retrain_job, self.s.dataset_path, api_bars, inc, self.policy.as_dict(), self.s.state_path,
            self.s.mlflow_tracking_uri, trigger)
        M.RETRAIN_REQUESTS.labels(result="started").inc()
        self.record("TRAIN", "STARTED", {"trigger": trigger, "replay_rows_visible": len(api_bars)}, eid)

    def check_retrain(self) -> None:
        on_disk = self.registry.current_entry()
        _, serving = self.registry.serving()
        if on_disk and (not serving or on_disk["version"] != serving["version"]):
            _, entry = self.registry.load_current()       # e.g. promoted by `make train` in another process
            if entry:
                self._set(model_version=entry["version"])
                self.record("PROMOTE", "RELOADED_FROM_REGISTRY", {"new_version": entry["version"],
                                                                  "old_version": (serving or {}).get("version")},
                            self.status.get("last_event_id"))
        fut = self.retrain_future
        if not fut or not fut.done():
            return
        self.retrain_future = None
        trig = self.retrain_trigger or {}
        eid = trig.get("event_id")
        try:
            res = fut.result()
        except Exception as exc:  # noqa: BLE001
            M.RETRAINS.labels(outcome="failed").inc()
            self.record("TRAIN", "FAILED", {"error": str(exc)[:500], "trigger": trig}, eid)
            return
        if res["status"] == "BLOCKED":
            M.RETRAIN_REQUESTS.labels(result="blocked").inc()
            self.record("RETRAIN_REQUESTED", "BLOCKED_INSUFFICIENT_DATA",
                        {"reason": res["reason"], "api_labeled_rows": res["api_labeled_rows"],
                         "label_cutoff": res["label_cutoff"], "will_retry": True,
                         "min_labeled_rows": self.policy.retrain_min_labeled_rows, "trigger": trig}, eid)
            return  # retrain_pending stays set -> retried automatically on a later event
        self.store.put("retrain_pending", None)
        gate, cand = res["gate"], res["candidate"]
        self.record("TRAIN", "SUCCEEDED", {k: res[k] for k in ("train_rows", "holdout_start", "holdout_end",
                                                               "label_cutoff", "mlflow_run_id", "seconds")}
                    | {"candidate_sha256": cand["sha256"], "trained_through": cand["trained_through"],
                       "data_version": trig.get("data_version"), "trigger_evidence_id": trig.get("evidence_id")}, eid)
        self.record("QUALITY_CHECK", "PASSED" if gate["passed"] else "FAILED", gate, eid)
        _, old = self.registry.serving()
        if gate["passed"]:
            entry = self.registry.promote(cand, f"drift retrain {trig.get('evidence_id')}",
                                          {"mlflow_run_id": res["mlflow_run_id"], "gate": gate,
                                           "data_version": trig.get("data_version")})
            serving = self.registry.serving()[1]
            M.RETRAINS.labels(outcome="promoted").inc()
            M.MODEL_INFO.info({"version": entry["version"], "sha256": entry["sha256"],
                               "trained_through": str(entry["trained_through"])})
            self._set(model_version=entry["version"])
            mlflow_tag_run(self.s.mlflow_tracking_uri, res["mlflow_run_id"],
                           {"stage": "production", "model_version": entry["version"]})
            self.record("PROMOTE", "SERVING", {"old_version": (old or {}).get("version"),
                                               "old_sha256": (old or {}).get("sha256"),
                                               "new_version": entry["version"], "new_sha256": entry["sha256"],
                                               "serving_confirmed": serving["version"] == entry["version"],
                                               "trained_through": entry["trained_through"]}, eid)
            self.write_manifest(entry, {"oos_holdout": gate, "data_version": trig.get("data_version")})
        else:
            self.registry.discard(cand)
            M.RETRAINS.labels(outcome="rejected").inc()
            mlflow_tag_run(self.s.mlflow_tracking_uri, res["mlflow_run_id"], {"stage": "rejected"})
            self.record("REJECT", "INCUMBENT_KEPT", {"candidate_sha256": cand["sha256"],
                                                     "incumbent_version": (old or {}).get("version"),
                                                     "failed_checks": [k for k, v in gate["checks"].items() if not v]},
                        eid)

    # ------------------------------------------------------------------ submission
    def _post(self, decision: dict, closed: bool = False) -> None:
        payload, eid = decision["payload"], decision["event_id"]
        deadline = parse_ts(decision.get("deadline_utc"))
        attempt = int(decision.get("attempts") or 0)
        while not self.stop_event.is_set():
            attempt += 1
            r = self.client.submit_prediction(payload)
            receipt = r.body if r.status in (200, 201) else None
            self.evidence.prediction_attempt(self.s.session_id, eid, attempt, payload, r.status, receipt, r.error)
            self.store.update_decision(self.s.session_id, eid, attempt=True, error=r.error)
            if r.status in (200, 201) and receipt and receipt.get("receipt_id"):
                self.store.update_decision(self.s.session_id, eid, status="ACCEPTED", receipt=receipt)
                M.PREDICTIONS.labels(status=payload["status"]).inc()
                self._set(state="SUBMITTED", last_receipt_id=receipt.get("receipt_id"))
                self.record("SUBMIT", "ACCEPTED", {"http_status": r.status, "receipt": receipt, "attempts": attempt,
                                                   "status": payload["status"]}, eid)
                return
            M.SUBMISSION_FAILURES.inc()
            if r.status in (401, 403, 409, 422) or closed:
                final = {401: "AUTH_ERROR", 403: "IDENTITY_ERROR", 409: "CONFLICT_OR_CLOSED",
                         422: "CONTRACT_ERROR"}.get(r.status, "CLOSED_RETRY_FAILED")
                self.store.update_decision(self.s.session_id, eid, status=final, error=r.error)
                self.record("ERROR", f"SUBMIT_{final}", {"http_status": r.status, "error": r.error,
                                                         "attempts": attempt}, eid)
                return
            now = self.client.server_now()
            if deadline and now >= deadline:
                self.store.update_decision(self.s.session_id, eid, status="EXPIRED", error="deadline passed")
                self.record("ERROR", "SUBMIT_DEADLINE_PASSED", {"http_status": r.status, "attempts": attempt}, eid)
                return
            if r.retry_after is not None:              # honour Retry-After: jitter only lengthens the wait
                wait = r.retry_after * (1.0 + 0.1 * random.random())
            else:
                wait = min(8.0, 0.5 * 2 ** min(attempt, 4)) * (0.9 + 0.2 * random.random())
            if deadline:
                if r.retry_after is not None and now + r.retry_after >= deadline:
                    self.store.update_decision(self.s.session_id, eid, status="EXPIRED",
                                               error="Retry-After beyond deadline")
                    self.record("ERROR", "SUBMIT_DEADLINE_PASSED", {"http_status": r.status, "attempts": attempt,
                                                                    "retry_after": r.retry_after}, eid)
                    return
                wait = min(wait, max(0.0, deadline - now - 0.5))
            self.sleep(wait)

    # ------------------------------------------------------------------ evidence outbox
    def outbox_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.flush_outbox()
            except Exception:  # noqa: BLE001
                log.exception("outbox flush failed")
            self.stop_event.wait(2)

    def flush_outbox(self) -> int:
        cutoff = parse_ts(self.store.get("evidence_deadline_utc"))
        if cutoff and self.client.server_now() > cutoff:
            return 0
        sent = 0
        for item in self.store.outbox_due():
            r = self.client.submit_evidence(item["payload"])
            receipt = r.body if r.status in (200, 201) else None
            self.evidence.evidence_receipt(item["payload"], r.status, receipt, r.error)
            if r.status in (200, 201):
                self.store.outbox_update(item["evidence_id"], "SENT", receipt=receipt)
                M.EVIDENCE_SENT.labels(result="accepted").inc()
                sent += 1
            elif r.status in (401, 403, 409, 413, 422):
                self.store.outbox_update(item["evidence_id"], f"REJECTED_{r.status}", error=r.error)
                M.EVIDENCE_SENT.labels(result="rejected").inc()
            else:
                delay = r.retry_after if r.retry_after is not None else min(300, 2 ** min(item["attempts"] + 1, 8))
                self.store.outbox_update(item["evidence_id"], "PENDING", error=r.error,
                                         next_try=time.time() + delay)
                M.EVIDENCE_SENT.labels(result="retry").inc()
                break
        M.OUTBOX.set(self.store.outbox_depth())
        return sent

    def write_session_summary(self) -> None:
        rows = self.store.matured_rows(self.s.session_id)
        scored = [r for r in rows if r["p"] is not None]
        summary = {"session_id": self.s.session_id, "decisions": self.store.count_decisions(),
                   "matured": len(rows), "outbox": self.store.outbox_counts()}
        if scored:
            p = np.array([r["p"] for r in scored])
            y = np.array([r["y"] for r in scored])
            b = np.array([r["base"] for r in scored])
            summary.update({"brier": float(np.mean((p - y) ** 2)), "baseline_brier": float(np.mean((b - y) ** 2)),
                            "accuracy": float(np.mean((p > 0.5) == (y == 1))),
                            "coverage": len(scored) / max(1, len(rows))})
        self.evidence.write_json(f"provenance/session_summary_{self.s.session_id}.json", summary)
        self.record("FETCH", "SESSION_SUMMARY", summary, None, central=False)
