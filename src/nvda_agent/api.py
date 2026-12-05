"""Student-hosted REST API (host port 8000)."""
from __future__ import annotations

import threading
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from . import metrics as M
from .agent import Agent
from .config import ConfigError, Settings


def create_app(settings: Settings | None, agent: Agent | None = None, config_error: str | None = None,
               start_agent: bool = True, read_only: bool = False) -> FastAPI:
    """read_only=True: API replica that never polls or submits; it serves the writer's state from the shared
    volume, so it can be scaled horizontally without creating a second submitter."""
    app = FastAPI(title="NVDA market intelligence (roll %s)" % (settings.roll_no if settings else "?"))
    state = {"agent": agent, "error": config_error}

    @app.on_event("startup")
    def _start() -> None:
        if state["agent"] is None and settings is not None and state["error"] is None:
            try:
                state["agent"] = Agent(settings)
            except (ConfigError, OSError, ValueError) as exc:
                state["error"] = str(exc)
        if state["error"]:
            M.init_series()
            M.CONFIG_OK.set(0)
            M.set_state("CONFIG_ERROR")
            return
        if start_agent and not read_only:
            threading.Thread(target=state["agent"].run, name="agent", daemon=True).start()

    @app.on_event("shutdown")
    def _stop() -> None:
        if state["agent"] is not None:
            state["agent"].stop_event.set()

    def roll() -> str | None:
        return settings.roll_no if settings else None

    landing = (Path(__file__).with_name("landing.html")).read_text(encoding="utf-8")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index():
        """Static landing page: links to the API, Grafana, Prometheus, Alertmanager, MLflow and the repo."""
        return HTMLResponse(landing)

    @app.get("/health")
    def health():
        return {"status": "ok", "roll_no": roll()}

    @app.get("/ready")
    def ready():
        a = state["agent"]
        if a is None or state["error"]:
            return JSONResponse({"ready": False, "model_version": None, "error": state["error"]}, 503)
        if read_only:
            entry = a.registry.current_entry()
            body = {"ready": entry is not None, "model_version": entry["version"] if entry else None,
                    "role": "read-only replica"}
            return JSONResponse(body, 200 if entry else 503)
        _, entry = a.registry.serving()
        hb = M.HEARTBEAT._value.get()
        stale = hb > 0 and time.time() - hb > 120
        ok = a.ready and entry is not None and not stale
        body = {"ready": ok, "model_version": entry["version"] if entry else None}
        if a.ready_error:
            body["error"] = a.ready_error
        if stale:
            body["error"] = "agent loop heartbeat stale"
        return JSONResponse(body, 200 if ok else 503)

    @app.get("/prediction/latest")
    def latest():
        a = state["agent"]
        d = a.store.latest_decision() if a else None
        if not d:
            return JSONResponse({"error_code": "NOT_FOUND", "message": "no prediction attempted yet"}, 404)
        return d["payload"]

    @app.get("/agent/status")
    def status():
        a = state["agent"]
        if a is None:
            return {"roll_no": roll(), "last_event_id": None, "state": "CONFIG_ERROR", "last_action": None,
                    "model_version": None, "drift_detected": False, "last_receipt_id": None,
                    "error": state["error"]}
        keys = ("roll_no", "last_event_id", "state", "last_action", "model_version", "drift_detected",
                "last_receipt_id")
        st = (a.store.get("status") or {}) if read_only else a.status
        return {k: st.get(k) for k in keys}

    @app.get("/metrics")
    def metrics():
        a = state["agent"]
        if a is not None:
            M.OUTBOX.set(a.store.outbox_depth())
        return Response(generate_latest(M.REGISTRY), media_type=CONTENT_TYPE_LATEST)

    return app
