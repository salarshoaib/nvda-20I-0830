"""Runtime configuration from environment variables (connection settings only; policy is frozen)."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace

from .policy import FROZEN_POLICY, OFFLINE_OVERRIDES, Policy

log = logging.getLogger(__name__)


class ConfigError(ValueError):
    """Raised when the configuration cannot be used (reported clearly, never silently ignored)."""


@dataclass(frozen=True)
class Settings:
    roll_no: str
    data_mode: str
    dataset_path: str
    market_api_url: str
    market_api_token: str
    session_id: str
    poll_seconds: float
    bars_limit: int
    evidence_path: str
    state_path: str
    mlflow_tracking_uri: str
    policy: Policy

    @property
    def replay(self) -> bool:
        return self.data_mode == "replay"

    def redacted(self) -> dict:
        return {
            "roll_no": self.roll_no,
            "data_mode": self.data_mode,
            "dataset_path": self.dataset_path,
            "market_api_url": self.market_api_url,
            "market_api_token": "***" if self.market_api_token else "",
            "session_id": self.session_id,
            "poll_seconds": self.poll_seconds,
            "bars_limit": self.bars_limit,
            "evidence_path": self.evidence_path,
            "state_path": self.state_path,
        }


def effective_policy(data_mode: str, env: dict) -> Policy:
    """Offline: optional overrides for experiments. Replay: always the frozen policy."""
    overrides = {}
    for var, (field, cast) in OFFLINE_OVERRIDES.items():
        raw = (env.get(var) or "").strip()
        if raw:
            overrides[field] = cast(raw)
    if not overrides:
        return FROZEN_POLICY
    if data_mode == "replay":
        log.warning("replay mode ignores policy overrides %s; frozen criteria are used", sorted(overrides))
        return FROZEN_POLICY
    return replace(FROZEN_POLICY, **overrides)


def load_settings(env: dict | None = None) -> Settings:
    env = dict(os.environ if env is None else env)
    roll_no = (env.get("ROLL_NO") or "").strip()
    mode = (env.get("DATA_MODE") or "offline").strip().lower()
    if mode not in ("offline", "replay"):
        raise ConfigError(f"DATA_MODE must be 'offline' or 'replay', got {mode!r}")
    try:
        poll = float(env.get("POLL_SECONDS") or 5)
        limit = int(env.get("BARS_LIMIT") or 750)
    except ValueError as exc:
        raise ConfigError(f"POLL_SECONDS/BARS_LIMIT must be numeric: {exc}") from exc
    if poll <= 0:
        raise ConfigError("POLL_SECONDS must be positive")
    if not 1 <= limit <= 1500:
        raise ConfigError("BARS_LIMIT must be an integer between 1 and 1500")
    settings = Settings(
        roll_no=roll_no,
        data_mode=mode,
        dataset_path=env.get("DATASET_PATH") or "/data/nvda.csv",
        market_api_url=(env.get("MARKET_API_URL") or "").strip().rstrip("/"),
        market_api_token=(env.get("MARKET_API_TOKEN") or "").strip(),
        session_id=(env.get("SESSION_ID") or "").strip(),
        poll_seconds=poll,
        bars_limit=limit,
        evidence_path=env.get("EVIDENCE_PATH") or "/evidence",
        state_path=env.get("STATE_PATH") or "/state",
        mlflow_tracking_uri=(env.get("MLFLOW_TRACKING_URI") or "").strip(),
        policy=effective_policy(mode, env),
    )
    if not roll_no:
        raise ConfigError("ROLL_NO is required (string, keep leading zeroes)")
    if settings.replay:
        missing = [k for k, v in (("MARKET_API_URL", settings.market_api_url),
                                  ("MARKET_API_TOKEN", settings.market_api_token),
                                  ("SESSION_ID", settings.session_id)) if not v]
        if missing:
            raise ConfigError("DATA_MODE=replay requires " + ", ".join(missing) + " in .env")
        if settings.market_api_url.endswith("/v1"):
            raise ConfigError("MARKET_API_URL must be the base URL without /v1")
    return settings
