"""Instructor API client (replay mode only). Bearer token on every request; server time tracked via Date header."""
from __future__ import annotations

import email.utils
import time
from dataclasses import dataclass

import httpx


@dataclass
class Response:
    status: int | None          # None = transport error
    body: dict | None
    raw: bytes
    error: str | None
    retry_after: float | None = None


class MarketClient:
    def __init__(self, base_url: str, token: str, timeout: float = 10.0, transport=None):
        if not base_url:
            raise ValueError("MarketClient needs MARKET_API_URL (replay mode only)")
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(base_url=self.base_url, timeout=timeout, transport=transport,
                                  headers={"Authorization": f"Bearer {token}"})
        self.clock_offset = 0.0     # server_time - local_time, seconds

    def close(self) -> None:
        self._http.close()

    def server_now(self) -> float:
        return time.time() + self.clock_offset

    def _track_clock(self, resp: httpx.Response) -> None:
        date = resp.headers.get("date")
        if date:
            try:
                server = email.utils.parsedate_to_datetime(date).timestamp()
                self.clock_offset = server - time.time()
            except (TypeError, ValueError):
                pass

    def _call(self, method: str, path: str, **kw) -> Response:
        try:
            r = self._http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            return Response(None, None, b"", f"{type(exc).__name__}: {exc}"[:300])
        self._track_clock(r)
        body = None
        try:
            parsed = r.json()
            body = parsed if isinstance(parsed, dict) else {"_non_object": parsed}
        except ValueError:
            body = None
        ra = r.headers.get("retry-after")
        retry_after = None
        if ra:
            try:
                retry_after = float(ra)
            except ValueError:
                try:
                    retry_after = max(0.0, email.utils.parsedate_to_datetime(ra).timestamp() - time.time())
                except (TypeError, ValueError):
                    retry_after = None
        err = None if r.status_code < 400 else (body or {}).get("error_code") or f"HTTP {r.status_code}"
        return Response(r.status_code, body, r.content, err, retry_after)

    def session(self) -> Response:
        return self._call("GET", "/v1/session")

    def bars(self, limit: int) -> Response:
        return self._call("GET", "/v1/bars", params={"limit": limit})

    def submit_prediction(self, payload: dict) -> Response:
        return self._call("POST", "/v1/predictions", json=payload)

    def submit_evidence(self, payload: dict) -> Response:
        return self._call("POST", "/v1/agent-events", json=payload)
