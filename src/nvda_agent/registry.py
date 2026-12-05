"""Model registry on the state volume: artifacts + an atomically replaced pointer file.

The serving model is whatever `current` points to. Promotion = new pointer (new version, new hash); the previous
model stays on disk as last-known-good. A base-rate artifact is always available as the final fallback.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time

from .model import NvdaModel, load_model, save_model
from .policy import FROZEN_POLICY

BASELINE_SPEC = {"type": "rolling_base_rate", "window": FROZEN_POLICY.baseline_window,
                 "clip": [FROZEN_POLICY.prob_clip_lo, FROZEN_POLICY.prob_clip_hi],
                 "description": "UP fraction of up to 60 latest visible labeled transitions"}


def _atomic_write(path: str, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Registry:
    def __init__(self, state_path: str):
        self.dir = os.path.join(state_path, "models")
        os.makedirs(self.dir, exist_ok=True)
        self.pointer = os.path.join(self.dir, "registry.json")
        self._lock = threading.RLock()
        self._model: NvdaModel | None = None
        self._entry: dict | None = None
        self.baseline_path = os.path.join(self.dir, "baseline-prior.json")
        if not os.path.exists(self.baseline_path):
            _atomic_write(self.baseline_path, json.dumps(BASELINE_SPEC, sort_keys=True).encode())
        with open(self.baseline_path, "rb") as f:
            self.baseline_sha = hashlib.sha256(f.read()).hexdigest()

    # ---- pointer ----
    def _read(self) -> dict:
        if not os.path.exists(self.pointer):
            return {"current": None, "history": [], "next_version": 1}
        with open(self.pointer, encoding="utf-8") as f:
            return json.load(f)

    def _write(self, reg: dict) -> None:
        _atomic_write(self.pointer, json.dumps(reg, indent=2, sort_keys=True).encode())

    def current_entry(self) -> dict | None:
        with self._lock:
            return self._read()["current"]

    def history(self) -> list[dict]:
        return self._read()["history"]

    # ---- registration ----
    def save_candidate(self, model: NvdaModel) -> dict:
        """Persist a candidate artifact (not serving). Version number is reserved only on promotion."""
        path, sha = save_model(model, self.dir, "candidate")
        return {"path": path, "sha256": sha, "trained_through": model.meta.get("trained_through"),
                "describe": {k: v for k, v in model.describe().items() if k != "features"}}

    def promote(self, candidate: dict, reason: str, extra: dict | None = None) -> dict:
        with self._lock:
            reg = self._read()
            n = reg["next_version"]
            version = f"nvda-v{n}-{candidate['sha256'][:8]}"
            final = os.path.join(self.dir, f"{version}.joblib")
            if candidate["path"] != final:
                os.replace(candidate["path"], final)
            model = load_model(final, candidate["sha256"])      # reload check: hash must match the gated bytes
            entry = {"version": version, "path": final, "sha256": candidate["sha256"],
                     "trained_through": candidate["trained_through"], "promoted_at": time.time(),
                     "reason": reason, "previous": (reg["current"] or {}).get("version"), **(extra or {})}
            reg["history"].append(entry)
            reg["current"] = entry
            reg["next_version"] = n + 1
            self._write(reg)
            self._model, self._entry = model, entry
            return entry

    def discard(self, candidate: dict) -> None:
        """Rejected candidates are kept for provenance under a rejected- name, never served."""
        if os.path.exists(candidate["path"]):
            os.replace(candidate["path"], candidate["path"].replace("candidate-", "rejected-"))

    # ---- serving ----
    def load_current(self) -> tuple[NvdaModel | None, dict | None]:
        """Load the pointer target; on a corrupt/missing artifact fall back through history (last known good)."""
        with self._lock:
            reg = self._read()
            chain = ([reg["current"]] if reg["current"] else []) + list(reversed(reg["history"]))
            for entry in chain:
                try:
                    model = load_model(entry["path"], entry["sha256"])
                except Exception:  # noqa: BLE001 - any unreadable artifact means try the previous one
                    continue
                if entry is not reg["current"]:
                    reg["current"] = entry | {"fallback_from": (reg["current"] or {}).get("version")}
                    self._write(reg)
                    entry = reg["current"]
                self._model, self._entry = model, entry
                return model, entry
            self._model, self._entry = None, None
            return None, None

    def serving(self) -> tuple[NvdaModel | None, dict | None]:
        with self._lock:
            return self._model, self._entry
