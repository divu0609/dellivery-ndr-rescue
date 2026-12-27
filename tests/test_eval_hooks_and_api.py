"""Integration tests for /api/eval hooks, opt-out, takeover, brand config, and 300-conv eval."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient
import httpx

from backend.config import Settings
from backend.eval_harness import run_eval_harness
from backend.main import create_app
from backend.tms_client import TMSClient


class _IntegrationTMSTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.shipments = {
            "DLV_ADDR": {
                "awb": "DLV_ADDR",
                "brand": "Bewakoof",
                "status": "NDR",
                "payment_mode": "COD",
                "cod_amount": 599,
                "address": {"line1": "Old Street", "city": "Bengaluru", "pincode": "560001"},
                "next_attempt": None,
                "opted_out": False,
                "timeline": [{"at": "2026-12-21T08:00:00Z", "event": "DELIVERY_FAILED", "detail": "ADDRESS_ISSUE"}],
            },
            "DLV_STOP": {
                "awb": "DLV_STOP",
                "brand": "Mamaearth",
                "status": "NDR",
                "payment_mode": "COD",
                "cod_amount": 299,
                "address": {"line1": "22 Park Rd", "city": "Chennai", "pincode": "600020"},
                "next_attempt": None,
                "opted_out": False,
                "timeline": [{"at": "2026-12-21T08:00:00Z", "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE"}],
            },
        }
        self.ndrs = {
            "DLV_ADDR": {
                "ndr_id": "NDR1",
                "awb": "DLV_ADDR",
                "brand": "Bewakoof",
                "reason_code": "ADDRESS_ISSUE",
                "attempt_no": 1,
                "payment_mode": "COD",
                "cod_amount": 599,
                "customer": {"name": "Asha", "phone": "9811122233", "preferred_language": "en"},
                "address": self.shipments["DLV_ADDR"]["address"],
            },
            "DLV_STOP": {
                "ndr_id": "NDR2",
                "awb": "DLV_STOP",
                "brand": "Mamaearth",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempt_no": 1,
                "payment_mode": "COD",
                "cod_amount": 299,
                "customer": {"name": "Karthik", "phone": "9844455566", "preferred_language": "ta"},
                "address": self.shipments["DLV_STOP"]["address"],
            },
        }

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/ndr":
            awb = request.url.params.get("awb")
            rows = [self.ndrs[awb]] if awb in self.ndrs else []
            return httpx.Response(200, json={"data": rows, "page": 1, "per_page": 50, "total": len(rows), "next_page": None})
        if path.startswith("/v1/pincodes/"):
            pin = path.rsplit("/", 1)[-1]
            ok = len(pin) == 6 and pin.isdigit()
            return httpx.Response(200, json={"pincode": pin, "valid": ok, "serviceable": ok})
        parts = path.strip("/").split("/")
        if len(parts) >= 3 and parts[0] == "v1" and parts[1] == "shipments":
            awb = parts[2]
            sh = self.shipments[awb]
            if request.method == "GET":
                return httpx.Response(200, json=sh)
            body = json.loads(request.content.decode("utf-8") or "{}")
            act = parts[3]
            if act == "address":
                sh["address"] = body
            elif act == "opt-out":
                sh["opted_out"] = True
            return httpx.Response(200, json=sh)
        return httpx.Response(404)


def _make_test_app(tmp_path: Path, eval_enabled: bool = True) -> tuple[TestClient, _IntegrationTMSTransport]:
    db = tmp_path / "test.db"
    cfg = Settings(database_path=str(db), enable_eval_hooks=eval_enabled, llm_provider="none")
    app = create_app(cfg)
    transport = _IntegrationTMSTransport()
    app.state.tms = TMSClient(base_url="https://mock.tms", max_retries=1, base_backoff=0.001, transport=transport)
    app.state.agent.tms = app.state.tms
    return TestClient(app), transport


def test_eval_hooks_address_pincode_rejection_and_confirmation(tmp_path: Path) -> None:
    client, transport = _make_test_app(tmp_path, eval_enabled=True)
    r0 = client.post("/api/eval/conversations", json={"awb": "DLV_ADDR", "tms_api_key": "k"})
    assert r0.status_code == 200
    cid = r0.json()["conversation_id"]
    assert len(r0.json()["messages"]) == 1

    # Invalid 5-digit pincode rejected
    r1 = client.post(
        f"/api/eval/conversations/{cid}/messages",
        json={"text": "House no is missing. Full address: Flat 302, Shanti Apartments, landmark SBI ATM, 56003"},
    )
    assert r1.status_code == 200
    assert "56003" in r1.json()["messages"][0]["text"]
    assert transport.shipments["DLV_ADDR"]["address"]["pincode"] == "560001"

    # Corrected 6-digit pincode -> confirmation prompt
    r2 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Sorry, it is 560038"})
    assert r2.status_code == 200
    assert "560038" in r2.json()["messages"][0]["text"]
    assert transport.shipments["DLV_ADDR"]["address"]["pincode"] == "560001"  # not written until confirmed

    # Confirmed -> written to TMS
    r3 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Yes, correct"})
    assert r3.status_code == 200
    assert transport.shipments["DLV_ADDR"]["address"]["pincode"] == "560038"

    detail = client.get(f"/api/conversations/{cid}").json()
    assert detail["conversation"]["status"] == "resolved"
    assert any(ev["event_type"] == "TMS_ADDRESS_UPDATE" for ev in detail["timeline"])


def test_stop_opt_out_reminder_takeover_and_eval_flag(tmp_path: Path) -> None:
    disabled_client, _ = _make_test_app(tmp_path / "dis", eval_enabled=False)
    res_disabled = disabled_client.post("/api/eval/conversations", json={"awb": "DLV_STOP", "tms_api_key": "k"})
    assert res_disabled.status_code == 403

    client, transport = _make_test_app(tmp_path / "en", eval_enabled=True)
    r0 = client.post("/api/eval/conversations", json={"awb": "DLV_STOP", "tms_api_key": "k"})
    cid = r0.json()["conversation_id"]

    # Reminder works once, then blocks duplicate
    rem1 = client.post(f"/api/conversations/{cid}/remind").json()
    assert rem1["sent"] is True
    rem2 = client.post(f"/api/conversations/{cid}/remind").json()
    assert rem2["sent"] is False

    # Simulated voice escalation works
    vc = client.post(f"/api/conversations/{cid}/voice-call").json()
    assert vc["triggered"] is True

    # Reset takeover so AI handles STOP
    client.post(f"/api/conversations/{cid}/takeover", json={"active": False})
    r_stop = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "STOP"})
    assert r_stop.status_code == 200
    assert len(r_stop.json()["messages"]) == 1
    assert transport.shipments["DLV_STOP"]["opted_out"] is True

    # Further customer messages receive 0 replies
    r_after = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Hello?"})
    assert r_after.json()["messages"] == []

    # Brand config update
    put_b = client.put(
        "/api/brands/Mamaearth",
        json={"tone": "formal", "allowed_actions": ["reattempt", "opt_out"], "allowed_languages": ["en", "ta"]},
    )
    assert put_b.status_code == 200
    assert put_b.json()["tone"] == "formal"


def test_eval_harness_300_conversations() -> None:
    dataset = Path(__file__).resolve().parent.parent / "data" / "pilot_pack" / "sample_conversations.jsonl"
    result = asyncio.run(run_eval_harness(dataset))
    assert result["total"] == 300
    assert result["accuracy_pct"] >= 98.0
    assert result["cost_per_rescued_inr"] < 10.0
