"""FastAPI application exposing Dellivery NDR Rescue APIs, Eval Hooks, and SPA frontend."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import AgentOrchestrator
from .config import Settings, get_settings
from .eval_harness import run_eval_harness
from .storage import Storage
from .tms_client import TMSClient, TMSClientError


class EvalStartRequest(BaseModel):
    awb: str
    tms_api_key: str


class MessageRequest(BaseModel):
    text: str


class SandboxTenantRequest(BaseModel):
    name: str = "dellivery-pilot"


class SandboxNdrRequest(BaseModel):
    tms_api_key: str
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str = "en"
    customer_name: str = "Aarav Sharma"


class SyncNdrRequest(BaseModel):
    tms_api_key: str
    max_pages: int = Field(default=1, ge=1, le=40)
    auto_start: bool = True
    limit_conversations: int = Field(default=15, ge=1, le=100)


class TakeoverRequest(BaseModel):
    active: bool


class BrandConfigRequest(BaseModel):
    tone: str = "warm_concise"
    allowed_actions: list[str]
    allowed_languages: list[str]


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    storage = Storage(cfg.database_path)
    tms = TMSClient(base_url=cfg.tms_base_url)
    agent = AgentOrchestrator(storage=storage, tms_client=tms, settings=cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        storage.close()

    app = FastAPI(title="Dellivery NDR Rescue", version="1.0.0", lifespan=lifespan)
    app.state.settings = cfg
    app.state.storage = storage
    app.state.tms = tms
    app.state.agent = agent

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "eval_hooks_enabled": cfg.enable_eval_hooks,
            "llm_provider": cfg.llm_provider,
            "tms_base_url": cfg.tms_base_url,
        }

    # --- Exact Automated Eval Hooks (gated by ENABLE_EVAL_HOOKS) ---
    @app.post("/api/eval/conversations")
    async def eval_start_conversation(body: EvalStartRequest) -> dict[str, Any]:
        if not cfg.enable_eval_hooks:
            raise HTTPException(status_code=403, detail="Eval hooks are disabled (set ENABLE_EVAL_HOOKS=true)")
        try:
            return await agent.start_conversation(awb=body.awb, tms_api_key=body.tms_api_key)
        except TMSClientError as exc:
            raise HTTPException(status_code=exc.status_code or 502, detail=str(exc)) from exc

    @app.post("/api/eval/conversations/{conv_id}/messages")
    async def eval_customer_message(conv_id: str, body: MessageRequest) -> dict[str, Any]:
        if not cfg.enable_eval_hooks:
            raise HTTPException(status_code=403, detail="Eval hooks are disabled (set ENABLE_EVAL_HOOKS=true)")
        try:
            return await agent.handle_customer_message(conv_id=conv_id, text=body.text)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except TMSClientError as exc:
            raise HTTPException(status_code=exc.status_code or 502, detail=str(exc)) from exc

    # --- Sandbox & Ingestion Endpoints ---
    @app.post("/api/sandbox/tenant")
    async def create_tenant(body: SandboxTenantRequest) -> dict[str, Any]:
        try:
            return await tms.create_sandbox_tenant(body.name)
        except TMSClientError as exc:
            raise HTTPException(status_code=exc.status_code or 502, detail=str(exc)) from exc

    @app.post("/api/sandbox/ndr")
    async def create_sandbox_ndr(body: SandboxNdrRequest) -> dict[str, Any]:
        try:
            ndr = await tms.create_sandbox_ndr(
                api_key=body.tms_api_key,
                reason_code=body.reason_code,
                language=body.language,
                customer_name=body.customer_name,
            )
            started = await agent.start_conversation(awb=ndr["awb"], tms_api_key=body.tms_api_key, ndr_payload=ndr)
            return {"ndr": ndr, **started}
        except TMSClientError as exc:
            raise HTTPException(status_code=exc.status_code or 502, detail=str(exc)) from exc

    @app.post("/api/tms/sync")
    async def sync_tms_ndrs(body: SyncNdrRequest) -> dict[str, Any]:
        try:
            ndrs = await tms.list_all_ndr(body.tms_api_key, status="open", per_page=50, max_pages=body.max_pages)
        except TMSClientError as exc:
            raise HTTPException(status_code=exc.status_code or 502, detail=str(exc)) from exc

        created_ids: list[str] = []
        skipped = 0
        for ndr in ndrs:
            awb = ndr["awb"]
            existing = storage.get_latest_conversation_by_awb(awb, body.tms_api_key)
            if existing:
                skipped += 1
                continue
            if body.auto_start and len(created_ids) < body.limit_conversations:
                started = await agent.start_conversation(awb=awb, tms_api_key=body.tms_api_key, ndr_payload=ndr)
                created_ids.append(started["conversation_id"])
        return {"fetched": len(ndrs), "started": len(created_ids), "skipped": skipped, "conversation_ids": created_ids}

    @app.post("/api/webhooks/tms")
    async def receive_tms_webhook(payload: dict[str, Any]) -> dict[str, Any]:
        event_type = payload.get("event") or "ndr.created"
        data = payload.get("data") or payload
        awb = data.get("awb")
        api_key = payload.get("tms_api_key") or cfg.tms_api_key
        if not awb:
            raise HTTPException(status_code=400, detail="Webhook payload missing awb")
        existing = storage.get_latest_conversation_by_awb(awb)
        if existing:
            storage.add_timeline_event(existing["id"], awb, "WEBHOOK_RECEIVED", f"Ignored duplicate {event_type}")
            return {"status": "duplicate", "conversation_id": existing["id"]}
        if not api_key:
            raise HTTPException(status_code=400, detail="No tms_api_key configured for webhook ingestion")
        started = await agent.start_conversation(awb=awb, tms_api_key=api_key, ndr_payload=data)
        return {"status": "started", **started}

    # --- Ops Console & Customer Chat Endpoints ---
    @app.get("/api/conversations")
    async def list_conversations(
        status: str | None = Query(default=None),
        reason_code: str | None = Query(default=None),
        brand: str | None = Query(default=None),
        language: str | None = Query(default=None),
        q: str | None = Query(default=None),
    ) -> dict[str, Any]:
        rows = storage.list_conversations(
            status=status or None,
            reason_code=reason_code or None,
            brand=brand or None,
            language=language or None,
            query=q or None,
        )
        return {"items": rows}

    @app.post("/api/conversations/start")
    async def start_conversation_api(body: EvalStartRequest) -> dict[str, Any]:
        try:
            return await agent.start_conversation(awb=body.awb, tms_api_key=body.tms_api_key)
        except TMSClientError as exc:
            raise HTTPException(status_code=exc.status_code or 502, detail=str(exc)) from exc

    @app.get("/api/conversations/{conv_id}")
    async def get_conversation_detail(conv_id: str, include_tms: bool = False) -> dict[str, Any]:
        conv = storage.get_conversation(conv_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        messages = storage.list_messages(conv_id)
        timeline = storage.list_timeline(conv_id)
        tms_snapshot = None
        if include_tms and conv.get("tms_api_key"):
            try:
                tms_snapshot = await tms.get_shipment(conv["tms_api_key"], conv["awb"])
            except TMSClientError:
                tms_snapshot = None
        return {
            "conversation": conv,
            "messages": messages,
            "timeline": timeline,
            "tms_snapshot": tms_snapshot,
        }

    @app.post("/api/conversations/{conv_id}/customer-message")
    async def customer_message_api(conv_id: str, body: MessageRequest) -> dict[str, Any]:
        try:
            return await agent.handle_customer_message(conv_id=conv_id, text=body.text)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except TMSClientError as exc:
            raise HTTPException(status_code=exc.status_code or 502, detail=str(exc)) from exc

    @app.post("/api/conversations/{conv_id}/ops-message")
    async def ops_message_api(conv_id: str, body: MessageRequest) -> dict[str, Any]:
        try:
            return agent.send_ops_message(conv_id=conv_id, text=body.text)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/conversations/{conv_id}/takeover")
    async def takeover_api(conv_id: str, body: TakeoverRequest) -> dict[str, Any]:
        conv = storage.get_conversation(conv_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        updated = storage.update_conversation(conv_id, human_takeover=body.active)
        storage.add_timeline_event(
            conv_id,
            conv["awb"],
            "HUMAN_TAKEOVER_ON" if body.active else "HUMAN_TAKEOVER_OFF",
            "Ops agent took over conversation" if body.active else "Returned conversation to AI agent",
        )
        return {"conversation": updated}

    @app.post("/api/conversations/{conv_id}/remind")
    async def remind_api(conv_id: str) -> dict[str, Any]:
        try:
            return await agent.send_reminder(conv_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/conversations/{conv_id}/voice-call")
    async def voice_call_api(conv_id: str) -> dict[str, Any]:
        try:
            return await agent.trigger_voice_escalation(conv_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/metrics")
    async def metrics_api() -> dict[str, Any]:
        return storage.get_metrics()

    @app.get("/api/brands")
    async def list_brands() -> dict[str, Any]:
        return {"items": storage.list_brand_configs()}

    @app.put("/api/brands/{brand}")
    async def upsert_brand(brand: str, body: BrandConfigRequest) -> dict[str, Any]:
        return storage.upsert_brand_config(
            brand=brand,
            tone=body.tone,
            allowed_actions=body.allowed_actions,
            allowed_languages=body.allowed_languages,
        )

    @app.post("/api/eval/run")
    async def run_eval_api() -> dict[str, Any]:
        dataset = Path(cfg.pilot_pack_dir) / "sample_conversations.jsonl"
        if not dataset.exists():
            raise HTTPException(status_code=404, detail=f"Eval dataset not found at {dataset}")
        return await run_eval_harness(dataset)

    # Serve built frontend SPA if present
    frontend_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
    if frontend_dist.exists():
        assets_dir = frontend_dist / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str) -> FileResponse:
            target = frontend_dist / full_path
            if full_path and target.is_file():
                return FileResponse(target)
            return FileResponse(frontend_dist / "index.html")

    return app


app = create_app()
