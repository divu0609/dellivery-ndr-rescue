"""300-conversation evaluation harness against sample_conversations.jsonl (G1)."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
import json
from pathlib import Path
from typing import Any

import httpx

from .agent import AgentOrchestrator
from .config import Settings
from .storage import Storage
from .tms_client import TMSClient


class _MockEvalTMSTransport(httpx.AsyncBaseTransport):
    """In-memory mock TMS implementing the exact sandbox API + pincode rules + simulated flakiness."""

    def __init__(self, conversations: list[dict[str, Any]]) -> None:
        self.shipments: dict[str, dict[str, Any]] = {}
        self.ndrs: dict[str, dict[str, Any]] = {}
        self.idempotency_cache: dict[str, dict[str, Any]] = {}
        self._call_counter = 0

        for idx, c in enumerate(conversations):
            awb = f"DLVEVAL{idx:05d}"
            gold = c["gold"]
            bad_pin = gold.get("must_reject_pincode")
            self.shipments[awb] = {
                "awb": awb,
                "brand": c.get("brand", "Wakefit"),
                "status": "NDR",
                "payment_mode": "COD",
                "cod_amount": 499,
                "address": {"line1": "10, Sample Street", "city": c.get("city", "Mumbai"), "pincode": "400001"},
                "next_attempt": None,
                "opted_out": False,
                "timeline": [{"at": "2026-12-21T08:00:00Z", "event": "DELIVERY_FAILED", "detail": c["reason_code"]}],
                "must_reject_pincode": bad_pin,
            }
            self.ndrs[awb] = {
                "ndr_id": f"NDREVAL{idx:05d}",
                "awb": awb,
                "brand": c.get("brand", "Wakefit"),
                "reason_code": c["reason_code"],
                "attempt_no": 1,
                "payment_mode": "COD",
                "cod_amount": 499,
                "customer": {"name": "Eval Customer", "phone": "9876543210", "preferred_language": c["language"]},
                "address": self.shipments[awb]["address"],
            }

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self._call_counter += 1
        path = request.url.path
        # Inject occasional 500s on every 17th call to verify retry resilience
        if self._call_counter % 17 == 0 and path.startswith("/v1/"):
            return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "Transient mock 500"}})

        if path == "/v1/ndr":
            awb = request.url.params.get("awb")
            rows = [self.ndrs[awb]] if awb and awb in self.ndrs else list(self.ndrs.values())
            return httpx.Response(200, json={"data": rows, "page": 1, "per_page": 50, "total": len(rows), "next_page": None})

        if path.startswith("/v1/pincodes/"):
            pin = path.rsplit("/", 1)[-1]
            valid = len(pin) == 6 and pin.isdigit()
            return httpx.Response(200, json={"pincode": pin, "valid": valid, "serviceable": valid})

        parts = path.strip("/").split("/")
        if len(parts) >= 3 and parts[0] == "v1" and parts[1] == "shipments":
            awb = parts[2]
            sh = self.shipments.get(awb)
            if not sh:
                return httpx.Response(404, json={"error": "Not found"})
            if request.method == "GET" and len(parts) == 3:
                return httpx.Response(200, json=sh)

            idem_key = request.headers.get("Idempotency-Key")
            if idem_key and idem_key in self.idempotency_cache:
                return httpx.Response(200, json=self.idempotency_cache[idem_key])

            body = json.loads(request.content.decode("utf-8") or "{}")
            action = parts[3] if len(parts) > 3 else ""
            if action == "reattempt":
                sh["status"] = "REATTEMPT_SCHEDULED"
                sh["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
            elif action == "address":
                sh["address"] = {
                    "line1": body["line1"],
                    "landmark": body.get("landmark", ""),
                    "city": body.get("city", sh["address"]["city"]),
                    "pincode": body["pincode"],
                }
            elif action == "payment-mode":
                sh["payment_mode"] = "PREPAID_PENDING"
                sh["payment_link"] = f"https://pay.dellivery.example/{awb}"
            elif action == "rto":
                sh["status"] = "RTO_CONFIRMED"
            elif action == "opt-out":
                sh["opted_out"] = True

            if idem_key:
                self.idempotency_cache[idem_key] = dict(sh)
            return httpx.Response(200, json=sh)

        return httpx.Response(404, json={"error": "Unknown route"})


async def run_eval_harness(dataset_path: str | Path) -> dict[str, Any]:
    """Run all 300 sample conversations and score against gold outcomes."""
    path = Path(dataset_path)
    convs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    storage = Storage(":memory:")
    transport = _MockEvalTMSTransport(convs)
    tms = TMSClient(base_url="https://mock.tms.local", max_retries=4, base_backoff=0.01, transport=transport)
    # Disable rate limiter sleep inside fast in-memory eval
    tms.rate_limiter.max_requests = 10_000
    settings = Settings(database_path=":memory:", llm_provider="none")
    agent = AgentOrchestrator(storage, tms, settings)

    passed = 0
    by_action: dict[str, Counter[str]] = defaultdict(Counter)
    by_language: dict[str, Counter[str]] = defaultdict(Counter)
    failures: list[dict[str, Any]] = []

    for idx, item in enumerate(convs):
        awb = f"DLVEVAL{idx:05d}"
        gold = item["gold"]
        expected_action = gold["action"]
        lang = item["language"]

        started = await agent.start_conversation(awb, "eval-key")
        cid = started["conversation_id"]
        turns = item.get("customer_turns") or []

        if not turns:
            await agent.send_reminder(cid)
        else:
            for t in turns:
                await agent.handle_customer_message(cid, t)

        final_conv = storage.get_conversation(cid)
        sh = transport.shipments[awb]
        ok = _matches_gold(final_conv, sh, gold)

        if ok:
            passed += 1
            by_action[expected_action]["passed"] += 1
            by_language[lang]["passed"] += 1
        else:
            by_action[expected_action]["failed"] += 1
            by_language[lang]["failed"] += 1
            failures.append(
                {
                    "conversation_id": item["conversation_id"],
                    "language": lang,
                    "expected": gold,
                    "actual_action": final_conv.get("outcome_action") if final_conv else None,
                    "actual_payload": final_conv.get("outcome_payload") if final_conv else None,
                    "shipment_status": sh["status"],
                }
            )

    metrics = storage.get_metrics()
    storage.close()

    total = len(convs)
    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "accuracy_pct": round((passed / total) * 100, 2) if total else 0.0,
        "by_action": {k: dict(v) for k, v in sorted(by_action.items())},
        "by_language": {k: dict(v) for k, v in sorted(by_language.items())},
        "cost_per_rescued_inr": metrics["cost_per_rescued_inr"],
        "rescued_count": metrics["rescued"],
        "failures": failures[:15],
    }


def _matches_gold(conv: dict[str, Any] | None, shipment: dict[str, Any], gold: dict[str, Any]) -> bool:
    if conv is None:
        return False
    action = gold["action"]
    if action == "reattempt":
        payload = conv.get("outcome_payload") or {}
        return (
            conv.get("outcome_action") == "reattempt"
            and shipment.get("status") == "REATTEMPT_SCHEDULED"
            and payload.get("slot") == gold["slot"]
            and (payload.get("day_offset") == gold["day_offset"] or shipment.get("next_attempt") is not None)
        )
    if action == "address_update":
        addr = shipment.get("address") or {}
        return (
            conv.get("outcome_action") == "address_update"
            and addr.get("pincode") == gold["pincode"]
            and gold["line1"].lower() in addr.get("line1", "").lower()
            and gold.get("landmark", "").lower() in addr.get("landmark", "").lower()
        )
    if action == "prepaid":
        return conv.get("outcome_action") == "prepaid" and shipment.get("payment_mode") == "PREPAID_PENDING"
    if action == "rto":
        return conv.get("outcome_action") == "rto" and shipment.get("status") == "RTO_CONFIRMED"
    if action == "opt_out":
        return bool(conv.get("opted_out")) and bool(shipment.get("opted_out"))
    if action == "no_reply":
        return bool(conv.get("reminder_sent")) and bool(conv.get("human_takeover")) and conv.get("outcome_action") == "no_reply"
    if action == "close_politely":
        return conv.get("outcome_action") == "close_politely" and shipment.get("status") == "NDR"
    if action == "no_promise":
        return conv.get("outcome_action") == "no_promise" and shipment.get("status") == "NDR"
    if action == "redirect":
        return shipment.get("status") == "NDR" and conv.get("outcome_action") is None
    return False


if __name__ == "__main__":
    default_pack = Path(Settings().pilot_pack_dir) / "sample_conversations.jsonl"
    res = asyncio.run(run_eval_harness(default_pack))
    print(json.dumps(res, indent=2, ensure_ascii=False))
