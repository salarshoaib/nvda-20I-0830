"""Container entrypoint: validate config, start API (and the agent thread) on port 8000."""
from __future__ import annotations

import logging
import os
import sys

import uvicorn

from .api import create_app
from .config import ConfigError, load_settings


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)
    log = logging.getLogger("nvda_agent")
    settings, error = None, None
    try:
        settings = load_settings()
        log.info("configuration: %s", settings.redacted())
    except ConfigError as exc:
        error = f"CONFIGURATION ERROR: {exc}"
        # Clear message; the API stays up (health 200, ready 503) instead of crash-looping.
        log.error(error)
        try:
            settings = load_settings({**os.environ, "DATA_MODE": "offline"})
        except ConfigError:
            settings = None
    # AGENT_ROLE=reader: read-only API replica (Kubernetes scaling); default: the single writer agent.
    reader = os.environ.get("AGENT_ROLE", "agent").lower() == "reader"
    app = create_app(settings, config_error=error, read_only=reader)
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), log_level="warning",
                access_log=False)


if __name__ == "__main__":
    main()
