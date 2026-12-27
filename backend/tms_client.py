"""Resilient TMS API client with rate limiting, retries/backoff, pagination, and idempotency (M2)."""

from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import random
import time
from typing import Any

import httpx


class TMSClientError(RuntimeError):
    """Raised when the TMS fails permanently or returns a non-retryable 4xx error."""

    def __init__(self, message: str, status_code: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


class KeyedRateLimiter:
    """Sliding-window per-API-key rate limiter honoring the 30 req/min TMS cap."""

    def __init__(self, max_requests: int = 28, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._timestamps: dict[str, deque[float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def acquire(self, key: str) -> None:
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            dq = self._timestamps.setdefault(key, deque())
            while True:
                now = time.monotonic()
                while dq and now - dq[0] >= self.window_seconds:
                    dq.popleft()
                if len(dq) < self.max_requests:
                    dq.append(now)
                    return
                wait_for = max(0.05, self.window_seconds - (now - dq[0]) + 0.05)
                await asyncio.sleep(wait_for)


def build_idempotency_key(awb: str, action: str, payload: dict[str, Any]) -> str:
    """Create a deterministic Idempotency-Key for a write operation."""
    canonical = f"{awb}|{action}|{sorted(payload.items())}"
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]
    return f"dlv-{awb}-{action}-{digest}"


class TMSClient:
    """Async client for Dellivery's sandbox TMS API."""

    def __init__(
        self,
        base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net",
        rate_limiter: KeyedRateLimiter | None = None,
        max_retries: int = 6,
        base_backoff: float = 0.35,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.rate_limiter = rate_limiter or KeyedRateLimiter()
        self.max_retries = max_retries
        self.base_backoff = base_backoff
        self.transport = transport

    async def _request(
        self,
        method: str,
        path: str,
        api_key: str | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        url = f"{self.base_url}{path}"
        last_exc: Exception | None = None

        async with httpx.AsyncClient(transport=self.transport, timeout=timeout) as client:
            for attempt in range(self.max_retries + 1):
                if api_key:
                    await self.rate_limiter.acquire(api_key)
                try:
                    resp = await client.request(method, url, headers=headers, params=params, json=json_body)
                except httpx.RequestError as exc:
                    last_exc = exc
                    if attempt < self.max_retries:
                        await asyncio.sleep(self._backoff_delay(attempt))
                        continue
                    raise TMSClientError(f"TMS network error after retries: {exc}") from exc

                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("Retry-After", "2") or 2)
                    if attempt < self.max_retries:
                        await asyncio.sleep(min(retry_after, 30.0) + random.uniform(0.05, 0.25))
                        continue
                    raise TMSClientError("TMS rate limit exceeded (429)", status_code=429)

                if resp.status_code >= 500:
                    last_exc = TMSClientError(f"TMS {resp.status_code}: {resp.text}", status_code=resp.status_code)
                    if attempt < self.max_retries:
                        await asyncio.sleep(self._backoff_delay(attempt))
                        continue
                    raise last_exc

                if resp.status_code >= 400:
                    try:
                        err_payload = resp.json()
                    except Exception:
                        err_payload = resp.text
                    raise TMSClientError(
                        f"TMS rejected {method} {path} ({resp.status_code}): {err_payload}",
                        status_code=resp.status_code,
                        payload=err_payload,
                    )

                return resp.json() if resp.content else {}

        raise TMSClientError(f"TMS request failed: {last_exc}")

    def _backoff_delay(self, attempt: int) -> float:
        return min(8.0, self.base_backoff * (2**attempt)) + random.uniform(0.02, 0.2)

    async def create_sandbox_tenant(self, name: str) -> dict[str, Any]:
        return await self._request("POST", "/v1/sandbox/tenants", json_body={"name": name})

    async def create_sandbox_ndr(
        self,
        api_key: str,
        reason_code: str,
        language: str = "en",
        customer_name: str = "Aarav Sharma",
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/v1/sandbox/ndr",
            api_key=api_key,
            json_body={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
        )

    async def list_ndr(
        self,
        api_key: str,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        awb: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"status": status, "page": page, "per_page": per_page}
        if awb:
            params["awb"] = awb
        return await self._request("GET", "/v1/ndr", api_key=api_key, params=params)

    async def list_all_ndr(
        self,
        api_key: str,
        status: str = "open",
        per_page: int = 50,
        max_pages: int | None = None,
    ) -> list[dict[str, Any]]:
        """Walk paginated `/v1/ndr` until `next_page` is null or `max_pages` is reached."""
        records: list[dict[str, Any]] = []
        page: int | None = 1
        pages_fetched = 0
        while page is not None:
            res = await self.list_ndr(api_key, status=status, page=page, per_page=per_page)
            records.extend(res.get("data", []))
            pages_fetched += 1
            if max_pages is not None and pages_fetched >= max_pages:
                break
            page = res.get("next_page")
        return records

    async def get_shipment(self, api_key: str, awb: str) -> dict[str, Any]:
        return await self._request("GET", f"/v1/shipments/{awb}", api_key=api_key)

    async def check_pincode(self, api_key: str, pincode: str) -> dict[str, Any]:
        return await self._request("GET", f"/v1/pincodes/{pincode}", api_key=api_key)

    async def schedule_reattempt(
        self,
        api_key: str,
        awb: str,
        date_str: str,
        slot: str,
        note: str = "Customer confirmed via WhatsApp",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = {"date": date_str, "slot": slot, "note": note}
        key = idempotency_key or build_idempotency_key(awb, "reattempt", payload)
        return await self._write_with_reconcile(
            api_key=api_key,
            awb=awb,
            path=f"/v1/shipments/{awb}/reattempt",
            payload=payload,
            idempotency_key=key,
            expected_check=lambda sh: sh.get("status") == "REATTEMPT_SCHEDULED"
            and (sh.get("next_attempt") or {}).get("date") == date_str
            and (sh.get("next_attempt") or {}).get("slot") == slot,
        )

    async def update_address(
        self,
        api_key: str,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        key = idempotency_key or build_idempotency_key(awb, "address", payload)
        return await self._write_with_reconcile(
            api_key=api_key,
            awb=awb,
            path=f"/v1/shipments/{awb}/address",
            payload=payload,
            idempotency_key=key,
            expected_check=lambda sh: (sh.get("address") or {}).get("pincode") == pincode
            and (sh.get("address") or {}).get("line1") == line1,
        )

    async def switch_to_prepaid(
        self,
        api_key: str,
        awb: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = {"mode": "prepaid"}
        key = idempotency_key or build_idempotency_key(awb, "payment-mode", payload)
        return await self._write_with_reconcile(
            api_key=api_key,
            awb=awb,
            path=f"/v1/shipments/{awb}/payment-mode",
            payload=payload,
            idempotency_key=key,
            expected_check=lambda sh: str(sh.get("payment_mode", "")).upper().startswith("PREPAID"),
        )

    async def confirm_rto(
        self,
        api_key: str,
        awb: str,
        reason: str = "Customer refused / cancelled via WhatsApp",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = {"reason": reason}
        key = idempotency_key or build_idempotency_key(awb, "rto", payload)
        return await self._write_with_reconcile(
            api_key=api_key,
            awb=awb,
            path=f"/v1/shipments/{awb}/rto",
            payload=payload,
            idempotency_key=key,
            expected_check=lambda sh: "RTO" in str(sh.get("status", "")).upper(),
        )

    async def opt_out(
        self,
        api_key: str,
        awb: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        key = idempotency_key or build_idempotency_key(awb, "opt-out", payload)
        return await self._write_with_reconcile(
            api_key=api_key,
            awb=awb,
            path=f"/v1/shipments/{awb}/opt-out",
            payload=payload,
            idempotency_key=key,
            expected_check=lambda sh: bool(sh.get("opted_out")),
        )

    async def _write_with_reconcile(
        self,
        api_key: str,
        awb: str,
        path: str,
        payload: dict[str, Any],
        idempotency_key: str,
        expected_check: Any,
    ) -> dict[str, Any]:
        """Execute an idempotent POST and verify shipment state if retries exhaust on dropped response."""
        try:
            return await self._request(
                "POST",
                path,
                api_key=api_key,
                json_body=payload,
                idempotency_key=idempotency_key,
            )
        except TMSClientError as exc:
            if exc.status_code is not None and 400 <= exc.status_code < 500 and exc.status_code != 429:
                raise
            # If the TMS dropped the response after succeeding, verify via GET /v1/shipments/{awb}.
            shipment = await self.get_shipment(api_key, awb)
            if expected_check(shipment):
                return shipment
            raise

    async def register_webhook(self, api_key: str, url: str) -> dict[str, Any]:
        return await self._request("POST", "/v1/webhooks", api_key=api_key, json_body={"url": url})
