# Dellivery NDR Rescue

AI-powered multilingual WhatsApp NDR rescue agent, resilient TMS integrator, and Ops Console built for Dellivery's 5-day FDE pilot.

- **Discovery Note (M1):** [docs/discovery.md](docs/discovery.md)
- **Live Stack:** FastAPI + SQLite + `httpx` (TMS client) + React / Vite / Tailwind SPA (served directly from FastAPI).
- **Languages:** English, Hinglish (Roman Hindi), Hindi (Devanagari), Tamil (script).

---

## Architecture

```text
TMS Sandbox (poll 50/page + webhook)
        │  [30 rpm sliding-window limiter + 5xx/429 backoff + Idempotency-Key]
        ▼
Agent Orchestrator (FastAPI + SQLite)
  ├─ Safety Guardrail (PII masking for logs/LLM, no discount/refund promises, STOP opt-out)
  ├─ Multilingual NLU + Optional PII-masked OpenAI/Gemini fallback
  ├─ Pre-Write Checks (GET /v1/pincodes/{pin}, IST today..+3d non-Sunday)
  └─ Timeline & Cost Ledger (₹ cost per rescued shipment)
        │
        ├─▶ WhatsApp-style Web Chat Simulator (/whatsapp tab)
        ├─▶ Gurugram Ops Console (filters, human takeover, 1-reminder + voice IVR, KPIs)
        └─▶ Automated Eval Hooks (/api/eval/conversations...)
```

---

## Quick Start (Local)

```powershell
# 1. Install Python dependencies
pip install -r requirements.txt

# 2. Build frontend SPA (optional if frontend/dist is already built)
cd frontend
npm install
npm run build
cd ..

# 3. Configure environment
copy .env.example .env

# 4. Start unified backend + frontend on port 8000
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000` in your browser:
1. Click **New Sandbox Key** (calls `POST /v1/sandbox/tenants` on the hosted TMS sandbox).
2. Click **Sync NDRs** or use **Spawn Test NDR** to start a conversation and test live in **WhatsApp Chat** or **Ops Console**.

---

## Automated Eval Hooks (`ENABLE_EVAL_HOOKS=true`)

- `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` -> returns `{"conversation_id", "messages": [{"text"}]}`
- `POST /api/eval/conversations/{id}/messages` with `{"text"}` -> returns `{"messages": [{"text"}]}` after pincode validation & idempotent TMS write-back.

---

## Tests & 300-Conversation Eval Harness

```powershell
# Unit & integration tests
python -m pytest -v

# Full 300-conversation evaluation harness (sample_conversations.jsonl)
python -m backend.eval_harness
```

---

## Docker Deployment

```bash
docker build -t dellivery-ndr-rescue .
docker run -p 8000:8000 -e ENABLE_EVAL_HOOKS=true dellivery-ndr-rescue
```

For platforms that detect a root-level FastAPI app, use `main:app` as the application entrypoint (or `uvicorn main:app --host 0.0.0.0 --port 8000` as the start command).

## Vercel Deployment

Import this GitHub repository into Vercel with the repository root as the project root. Vercel uses `main:app` for FastAPI and builds the React frontend during deployment. Set `DATABASE_PATH` to `/tmp/dellivery.db` in the Vercel project environment variables; Vercel's local filesystem is temporary, so SQLite data may be lost between function instances or deployments. Use a managed persistent database before handling real operations.
