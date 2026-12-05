"""Local evidence: UTF-8 JSON Lines logs, raw snapshot archive. Never contains tokens."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading

_lock = threading.Lock()
_SECRET_RE = re.compile(r"(Bearer\s+[A-Za-z0-9._~+/=-]+|hooks\.slack\.com/services/[A-Za-z0-9/]+)")


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def scrub(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", text)


class Evidence:
    def __init__(self, root: str, roll_no: str, secrets: tuple[str, ...] = ()):
        self.root = root
        self.roll_no = roll_no
        self.secrets = tuple(s for s in secrets if s)
        for sub in ("", "snapshots", "models", "provenance"):
            os.makedirs(os.path.join(root, sub), exist_ok=True)

    def _clean(self, line: str) -> str:
        for s in self.secrets:
            line = line.replace(s, "[REDACTED]")
        return scrub(line)

    def append(self, name: str, record: dict) -> None:
        line = self._clean(json.dumps(record, ensure_ascii=False, sort_keys=False, default=str))
        with _lock, open(os.path.join(self.root, name), "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def prediction_attempt(self, session_id, event_id, attempt_no, payload, http_status, receipt, error):
        self.append("predictions.jsonl", {
            "timestamp_utc": utcnow(), "roll_no": self.roll_no, "session_id": session_id, "event_id": event_id,
            "attempt_no": attempt_no, "payload": payload, "http_status": http_status, "receipt": receipt,
            "error": error})

    def agent_event(self, session_id, event_id, action, outcome, model_version, details) -> dict:
        rec = {"timestamp_utc": utcnow(), "roll_no": self.roll_no, "session_id": session_id, "event_id": event_id,
               "action": action, "outcome": outcome, "model_version": model_version, "details": details}
        self.append("agent_events.jsonl", rec)
        return rec

    def evidence_receipt(self, payload, http_status, receipt, error) -> None:
        self.append("agent_receipts.jsonl", {"payload": payload, "http_status": http_status, "receipt": receipt,
                                             "timestamp_utc": utcnow(), "error": error})

    def archive_snapshot(self, session_id: str, event_id: str | None, raw: bytes) -> str:
        """Store the response body byte-for-byte (never rewritten)."""
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", f"{session_id}__{event_id or 'warmup'}")
        d = os.path.join(self.root, "snapshots")
        path = os.path.join(d, f"{safe}.json")
        n = 1
        while os.path.exists(path):
            n += 1
            path = os.path.join(d, f"{safe}__{n}.json")
        with open(path, "wb") as f:
            f.write(raw)
        return os.path.relpath(path, self.root)

    def write_json(self, rel: str, obj) -> str:
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(self._clean(json.dumps(obj, indent=2, default=str)) + "\n")
        return rel
