"""Unit tests for TMS client resilience, rate limiting, idempotency, and PII safety."""

from __future__ import annotations

import asyncio
from datetime import date
import json

import httpx
import pytest

from backend.nlu import resolve_reattempt_date
from backend.safety import contains_forbidden_promise, is_opt_out_message, mask_pii, sanitize_outbound_reply
from backend.tms_client import KeyedRateLimiter, TMSClient, build_idempotency_key


def test_pii_masking_and_guardrails() -> None:
    raw = "Call 9167021521 or +91 9876543210, email test@example.com, address Flat 302, Shanti Apartments, Sector 21"
    masked = mask_pii(raw, known_phones=["9167021521"], known_addresses=["Flat 302, Shanti Apartments, Sector 21"])
    assert "9167021521" not in masked
    assert "9876543210" not in masked
    assert "test@example.com" not in masked
    assert "Shanti Apartments" not in masked
    assert "[PHONE_REDACTED]" in masked
    assert "[EMAIL_REDACTED]" in masked
    assert "[ADDRESS_REDACTED]" in masked

    assert contains_forbidden_promise("We will give you 10% discount if you accept")
    assert contains_forbidden_promise("You will get a refund on delivery")
    assert not contains_forbidden_promise("I cannot offer any refund or discount.")
    sanitized = sanitize_outbound_reply("We can offer 20% off today!", fallback="No discounts allowed.")
    assert sanitized == "No discounts allowed."

    assert is_opt_out_message("STOP")
    assert is_opt_out_message("stop bhejna band karo")
    assert not is_opt_out_message("Please deliver tomorrow morning")


def test_sunday_reattempt_date_shifted() -> None:
    # 2026-12-26 is Saturday; day_offset=1 is Sunday -> shifted to Monday 2026-12-28
    sat = date(2026, 12, 26)
    target, offset, shifted = resolve_reattempt_date(1, base_date=sat)
    assert shifted is True
    assert target == "2026-12-28"
    assert offset == 2
    assert date.fromisoformat(target).weekday() != 6


def test_tms_pagination_retries_and_dropped_response_idempotency() -> None:
    calls: list[tuple[str, str, str | None]] = []
    shipment_state = {
        "awb": "DLV100",
        "brand": "boAt",
        "status": "NDR",
        "payment_mode": "COD",
        "cod_amount": 500,
        "address": {"line1": "10 Main Rd", "city": "Mumbai", "pincode": "400001"},
        "next_attempt": None,
        "opted_out": False,
        "timeline": [],
    }
    write_attempts = 0

    class FlakyTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal write_attempts
            idem = request.headers.get("Idempotency-Key")
            calls.append((request.method, str(request.url), idem))

            if request.url.path == "/v1/ndr":
                page = int(request.url.params.get("page", "1"))
                if page == 1 and sum(1 for m, u, _ in calls if "/v1/ndr" in u) == 1:
                    return httpx.Response(500, json={"error": "flaky 500"})
                if page == 1:
                    return httpx.Response(200, json={"data": [{"awb": "DLV100"}], "page": 1, "per_page": 1, "total": 2, "next_page": 2})
                return httpx.Response(200, json={"data": [{"awb": "DLV101"}], "page": 2, "per_page": 1, "total": 2, "next_page": None})

            if request.url.path == "/v1/shipments/DLV100/reattempt":
                write_attempts += 1
                body = json.loads(request.content.decode("utf-8"))
                # Simulate TMS applying the write on attempt 1, then dropping the response (502/timeout) every time!
                if write_attempts == 1:
                    shipment_state["status"] = "REATTEMPT_SCHEDULED"
                    shipment_state["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
                return httpx.Response(502, json={"error": "dropped response"})

            if request.url.path == "/v1/shipments/DLV100":
                return httpx.Response(200, json=shipment_state)

            return httpx.Response(404)

    async def scenario() -> None:
        client = TMSClient(
            base_url="https://mock.tms",
            rate_limiter=KeyedRateLimiter(max_requests=100, window_seconds=1.0),
            max_retries=2,
            base_backoff=0.005,
            transport=FlakyTransport(),
        )
        all_ndrs = await client.list_all_ndr("k1", per_page=1)
        assert [x["awb"] for x in all_ndrs] == ["DLV100", "DLV101"]

        key = build_idempotency_key("DLV100", "reattempt", {"date": "2026-12-22", "slot": "morning"})
        res = await client.schedule_reattempt("k1", "DLV100", "2026-12-22", "morning", idempotency_key=key)
        assert res["status"] == "REATTEMPT_SCHEDULED"
        assert res["next_attempt"] == {"date": "2026-12-22", "slot": "morning"}
        # All retries sent the exact same Idempotency-Key
        reattempt_keys = {k for m, u, k in calls if "/reattempt" in u}
        assert reattempt_keys == {key}

    asyncio.run(scenario())
