"""Durable agent state in SQLite (WAL). One connection per thread; all writes are short transactions."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
  session_id TEXT NOT NULL, event_id TEXT NOT NULL, as_of TEXT, target_date TEXT, deadline_utc TEXT,
  payload TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT, attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  PRIMARY KEY (session_id, event_id));
CREATE TABLE IF NOT EXISTS bars (
  session_id TEXT NOT NULL, date TEXT NOT NULL, open REAL, high REAL, low REAL, close REAL, volume INTEGER,
  event_id TEXT, PRIMARY KEY (session_id, date));
CREATE TABLE IF NOT EXISTS outbox (
  evidence_id TEXT PRIMARY KEY, session_id TEXT, payload TEXT NOT NULL, status TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, receipt TEXT, last_error TEXT, next_try REAL NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS matured (
  session_id TEXT NOT NULL, event_id TEXT NOT NULL, as_of TEXT, target_date TEXT, p REAL, base REAL, y REAL,
  status TEXT, PRIMARY KEY (session_id, event_id));
CREATE TABLE IF NOT EXISTS validation_seen (session_id TEXT, row_key TEXT, PRIMARY KEY (session_id, row_key));
"""


class Store:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path = path
        self._local = threading.local()
        self._lock = threading.RLock()
        with self.conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=30000")
            c.execute("PRAGMA synchronous=NORMAL")
            self._local.c = c
        return c

    def tx(self):
        return _Tx(self)

    # ---- kv ----
    def get(self, key: str, default=None):
        row = self.conn().execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key: str, value) -> None:
        self.conn().execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, json.dumps(value)))

    # ---- decisions ----
    def get_decision(self, session_id: str, event_id: str) -> dict | None:
        row = self.conn().execute("SELECT * FROM decisions WHERE session_id=? AND event_id=?",
                                  (session_id, event_id)).fetchone()
        return _decision(row)

    def insert_decision(self, session_id, event_id, as_of, target_date, deadline, payload: dict) -> bool:
        """Insert once. Returns False if a decision for this event already exists (never overwritten)."""
        now = time.time()
        cur = self.conn().execute(
            "INSERT OR IGNORE INTO decisions(session_id,event_id,as_of,target_date,deadline_utc,payload,status,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,'PENDING',?,?)",
            (session_id, event_id, as_of, target_date, deadline, json.dumps(payload, sort_keys=True), now, now))
        return cur.rowcount == 1

    def update_decision(self, session_id, event_id, *, status=None, receipt=None, error=None, attempt=False):
        sets, args = ["updated_at=?"], [time.time()]
        if status:
            sets.append("status=?")
            args.append(status)
        if receipt is not None:
            sets.append("receipt=?")
            args.append(json.dumps(receipt))
        if error is not None:
            sets.append("last_error=?")
            args.append(error)
        if attempt:
            sets.append("attempts=attempts+1")
        args += [session_id, event_id]
        self.conn().execute(f"UPDATE decisions SET {','.join(sets)} WHERE session_id=? AND event_id=?", args)

    def pending_decisions(self, session_id: str) -> list[dict]:
        rows = self.conn().execute("SELECT * FROM decisions WHERE session_id=? AND status='PENDING' "
                                   "ORDER BY created_at", (session_id,)).fetchall()
        return [_decision(r) for r in rows]

    def latest_decision(self) -> dict | None:
        row = self.conn().execute("SELECT * FROM decisions ORDER BY created_at DESC LIMIT 1").fetchone()
        return _decision(row)

    def count_decisions(self) -> dict:
        rows = self.conn().execute("SELECT status, COUNT(*) n FROM decisions GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rows}

    # ---- clean bar history (per session) ----
    def upsert_bars(self, session_id: str, rows: list[dict], event_id: str | None) -> None:
        c = self.conn()
        with self.tx():
            c.executemany("INSERT INTO bars(session_id,date,open,high,low,close,volume,event_id) "
                          "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(session_id,date) DO UPDATE SET open=excluded.open,"
                          "high=excluded.high,low=excluded.low,close=excluded.close,volume=excluded.volume,"
                          "event_id=excluded.event_id",
                          [(session_id, r["date"], r["open"], r["high"], r["low"], r["close"], r["volume"], event_id)
                           for r in rows])

    def delete_bars(self, session_id: str, dates: list[str]) -> None:
        self.conn().executemany("DELETE FROM bars WHERE session_id=? AND date=?", [(session_id, d) for d in dates])

    def bars(self, session_id: str) -> list[dict]:
        rows = self.conn().execute("SELECT date,open,high,low,close,volume FROM bars WHERE session_id=? "
                                   "ORDER BY date", (session_id,)).fetchall()
        return [dict(r) for r in rows]

    # ---- outbox ----
    def outbox_add(self, evidence_id: str, session_id: str, payload: dict) -> bool:
        now = time.time()
        cur = self.conn().execute("INSERT OR IGNORE INTO outbox(evidence_id,session_id,payload,status,next_try,"
                                  "created_at) VALUES(?,?,?,'PENDING',?,?)",
                                  (evidence_id, session_id, json.dumps(payload, sort_keys=True), now, now))
        return cur.rowcount == 1

    def outbox_due(self, limit: int = 20) -> list[dict]:
        rows = self.conn().execute("SELECT * FROM outbox WHERE status='PENDING' AND next_try<=? ORDER BY created_at "
                                   "LIMIT ?", (time.time(), limit)).fetchall()
        return [dict(r) | {"payload": json.loads(r["payload"])} for r in rows]

    def outbox_update(self, evidence_id, status, *, receipt=None, error=None, next_try=None):
        self.conn().execute("UPDATE outbox SET status=?, receipt=COALESCE(?,receipt), last_error=?, "
                            "attempts=attempts+1, next_try=COALESCE(?,next_try) WHERE evidence_id=?",
                            (status, json.dumps(receipt) if receipt is not None else None, error, next_try,
                             evidence_id))

    def outbox_depth(self) -> int:
        return self.conn().execute("SELECT COUNT(*) FROM outbox WHERE status='PENDING'").fetchone()[0]

    def outbox_counts(self) -> dict:
        rows = self.conn().execute("SELECT status, COUNT(*) n FROM outbox GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rows}

    # ---- matured labels ----
    def add_forecast(self, session_id, event_id, as_of, target_date, p, base, status) -> None:
        self.conn().execute("INSERT OR IGNORE INTO matured(session_id,event_id,as_of,target_date,p,base,y,status) "
                            "VALUES(?,?,?,?,?,?,NULL,?)", (session_id, event_id, as_of, target_date, p, base, status))

    def unmatured(self, session_id: str) -> list[dict]:
        rows = self.conn().execute("SELECT * FROM matured WHERE session_id=? AND y IS NULL", (session_id,)).fetchall()
        return [dict(r) for r in rows]

    def set_outcome(self, session_id, event_id, y: float) -> None:
        self.conn().execute("UPDATE matured SET y=? WHERE session_id=? AND event_id=?", (y, session_id, event_id))

    def matured_rows(self, session_id: str) -> list[dict]:
        rows = self.conn().execute("SELECT * FROM matured WHERE session_id=? AND y IS NOT NULL ORDER BY as_of",
                                   (session_id,)).fetchall()
        return [dict(r) for r in rows]

    def seen_validation(self, session_id: str, row_key: str) -> bool:
        cur = self.conn().execute("INSERT OR IGNORE INTO validation_seen(session_id,row_key) VALUES(?,?)",
                                  (session_id, row_key))
        return cur.rowcount == 0


class _Tx:
    def __init__(self, store: Store):
        self.store = store

    def __enter__(self):
        self.store._lock.acquire()
        self.store.conn().execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc_type, exc, tb):
        c = self.store.conn()
        c.execute("ROLLBACK" if exc_type else "COMMIT")
        self.store._lock.release()
        return False


def _decision(row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    d["payload"] = json.loads(d["payload"])
    d["receipt"] = json.loads(d["receipt"]) if d.get("receipt") else None
    return d
