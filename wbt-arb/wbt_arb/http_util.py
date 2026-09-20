from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional

import requests

LOGGER = logging.getLogger("wbt_arb.http")


class RateLimiter:
    def __init__(self, min_interval_sec: float) -> None:
        self.min_interval_sec = max(0.0, min_interval_sec)
        self._lock = threading.Lock()
        self._next_ok = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = self._next_ok - now
            if delay > 0:
                time.sleep(delay)
                now = time.monotonic()
            self._next_ok = now + self.min_interval_sec


class HttpClient:
    def __init__(
        self,
        *,
        name: str,
        timeout: float,
        min_interval_sec: float,
        session: Optional[requests.Session] = None,
        max_retries: int = 3,
    ) -> None:
        self.name = name
        self.timeout = timeout
        self.limiter = RateLimiter(min_interval_sec)
        self.session = session or requests.Session()
        self.max_retries = max_retries

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        data: Any = None,
        json: Any = None,
        headers: Optional[dict[str, str]] = None,
    ) -> Any:
        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self.limiter.wait()
            try:
                response = self.session.request(
                    method,
                    url,
                    params=params,
                    data=data,
                    json=json,
                    headers=headers,
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                last_error = exc
                LOGGER.warning("%s %s %s failed: %s", self.name, method, url, exc)
                time.sleep(min(2 ** attempt, 8))
                continue

            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                sleep_for = float(retry_after) if retry_after else min(2 ** attempt, 8)
                LOGGER.warning(
                    "%s rate-limited (%s), sleeping %.1fs",
                    self.name,
                    response.status_code,
                    sleep_for,
                )
                time.sleep(sleep_for)
                last_error = RuntimeError(f"{self.name} HTTP 429")
                continue

            if response.status_code >= 500:
                last_error = RuntimeError(
                    f"{self.name} HTTP {response.status_code}: {response.text[:300]}"
                )
                time.sleep(min(2 ** attempt, 8))
                continue

            if response.status_code >= 400:
                raise RuntimeError(
                    f"{self.name} HTTP {response.status_code}: {response.text[:500]}"
                )

            if not response.content:
                return {}
            try:
                return response.json()
            except ValueError as exc:
                raise RuntimeError(
                    f"{self.name} invalid JSON from {url}: {response.text[:300]}"
                ) from exc

        raise RuntimeError(f"{self.name} request failed after retries: {last_error}")
