# Discovery & Scoping Note — Dellivery NDR Rescue

**Author:** Forward Deployed Engineer (5-Day Placement)
**Sponsor:** Head of Last-Mile Operations, Dellivery
**Target Rollout:** Pilot across 10 D2C brands (~2,000 NDRs/cycle)

---

## 1. Users & Stakeholders

| Role | Primary Need | Key Interface |
| :--- | :--- | :--- |
| **End Customer (COD Buyer)** | Quick, low-friction resolution on WhatsApp in their preferred language (English, Hindi, Hinglish, Tamil) without spam or pressure. | WhatsApp-style chat |
| **NDR Desk Agent (40-person Gurugram team)** | Live visibility into AI chats, clear per-shipment timeline, ability to take over escalated/abusive/no-reply threads instantly. | Ops Console + Human Takeover |
| **Head of Last-Mile Ops** | Reduce RTO freight loss (₹150–₹200/RTO), track rescued %, median time to resolve, and verify cost per rescued shipment stays well below ₹10. | Ops Console KPIs & Cost Tracker |
| **TMS / Platform Engineering** | Respect legacy 30 req/min rate limit, survive 5xx/dropped responses, never double-book a courier re-attempt, and honor `STOP` opt-outs. | Idempotent TMS Sync & Write-back |
| **D2C Brand Partners** | Preserve brand tone, never offer unauthorized discounts/refunds/free delivery, and recover genuine COD orders. | Brand Config (tone, allowed actions, languages) |

---

## 2. Today's Process & Bottlenecks

1. **Failed First Attempt (~18% of COD orders):** Couriers log NDRs (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, `COD_NOT_READY`) into the legacy TMS.
2. **Manual Spreadsheet Calling:** The 40-person Gurugram desk exports spreadsheets and calls customers manually.
3. **Low Reach & Late Cutoffs:** Only ~35% of customers answer unknown phone calls, often after the courier dispatch cutoff has already triggered an automatic Return-to-Origin (RTO).
4. **Operational & Compliance Gaps:** Ad-hoc manual reschedules have previously caused duplicate courier allocations, and unscripted calls risk unauthorized discount promises.

---

## 3. Measurable Success Metrics (4-Week Pilot)

| Metric | Baseline | Pilot Target | How Measured |
| :--- | :--- | :--- | :--- |
| **Pilot Brand RTO Rate** | 31% | **< 24%** | TMS final shipment status (`RTO_CONFIRMED` / total COD NDRs) |
| **First-Attempt Contact Rate** | ~35% (manual voice) | **> 75%** within **30 min** of NDR | Outbound dispatch timestamp minus `attempted_at` |
| **Re-Attempt Success Rate** | — | **> 70%** | Rescheduled shipments delivered on next courier run |
| **Median Time to Resolve** | Multi-hour / next day | **< 2 hours** | `resolved_at - created_at` across confirmed outcomes |
| **AI Cost per Rescued Shipment** | Manual labor | **< ₹10** (target < ₹1) | LLM + WhatsApp messaging cost / rescued shipments |
| **Duplicate Write-Back Rate** | Non-zero | **0%** | Unique `Idempotency-Key` ledger verified against TMS timeline |

---

## 4. Scope & Non-Scope

### In Scope (5-Day Pilot MVP)
- **Reliable TMS Ingestion:** Paginated polling (`GET /v1/ndr`, 50/page) as primary source of truth + webhook listener (`POST /v1/webhooks/tms`) for low latency, guarded by a strict ≤ 30 req/min rate limiter and exponential backoff retries on `5xx`/`429`.
- **Multilingual WhatsApp Agent:** Reason-aware outreach and multi-turn resolution in **English, Hindi (Devanagari), Hinglish (Roman), and Tamil (script)** across all 5 NDR reason codes, with a mandatory confirmation turn before any TMS mutation.
- **Pre-Write Validation & Idempotency:** Pincode format + `GET /v1/pincodes/{pincode}` serviceability check before address updates; IST date/Sunday check (`0–3` days ahead, non-Sunday) before re-attempt scheduling; deterministic `Idempotency-Key` on all writes.
- **Safety & Compliance:** PII masking (`[PHONE_REDACTED]`, `[ADDRESS_REDACTED]`) in all LLM prompts and logs; strict anti-promise guardrail (no refunds/discounts/free delivery); immediate `STOP` opt-out write-back (`POST /v1/shipments/{awb}/opt-out`) with permanent silence afterwards.
- **Ops Console & Evaluability:** Live queue with filters, full per-shipment timeline, one-click human takeover, single-reminder + simulated outbound voice escalation for non-responders, per-brand config, `/api/eval/*` hooks, and 300-conversation eval harness.

### Explicitly Out of Scope (Non-Scope)
- Courier beat routing, rider assignment, or physical warehouse manifest generation.
- Issuing refunds, promo codes, wallet credits, or order discounts.
- Live WhatsApp Business API (WABA) Meta verification / payment gateway settlement (TMS generates the prepaid link).
- Deep unprompted outbound calling via telephony carrier (provided as a simulated voice-escalation script/handoff trigger in pilot).

---

## 5. Key Risks & Mitigations

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **TMS drops response after write succeeds** | Retrying without protection double-books courier slot. | Persist deterministic `Idempotency-Key` per `(awb, action, turn_payload)` in SQLite and always send it on `POST` writes; reconcile via `GET /v1/shipments/{awb}` on ambiguous errors. |
| **TMS 30 req/min rate limit & random 500s** | Polling + writes collide and fail. | Centralized sliding-window/token-bucket limiter (`< 28 rpm` budget), honor `Retry-After` on `429`, exponential backoff on `5xx`, and reserve write capacity over background polling. |
| **Wrong reschedule / hallucinated slot or invalid pincode** | Failed second delivery attempt & courier penalty. | Never write without explicit customer confirmation turn; validate IST `0–3` day non-Sunday window and `GET /v1/pincodes/{pincode}` serviceability before calling TMS. |
| **PII leakage to external LLM or logs** | Legal/privacy violation. | Regex + entity masker strips phone numbers, street addresses, and emails before any LLM call or log write; raw PII remains only in local SQLite & TMS writes. |
| **Customer spam or ignored `STOP`** | Legal liability & brand churn. | Enforce max 1 outbound reminder before handing to ops; check local + TMS `opted_out` flag before every outbound send; `STOP` immediately locks thread. |

---

## 6. Week-1 Live Rollout Measurement Plan
1. **Shadow Audit (Days 1–2):** Sample 100% of `reattempt` and `address_update` transcripts alongside the NDR desk leads to verify slot/date extraction accuracy (`0` Sunday or unconfirmed writes).
2. **Delivery & Latency Funnel:** Track `% NDRs contacted < 30 min`, `429`/`5xx` retry recovery rate, and TMS write mismatch rate.
3. **Human Escalation Load:** Monitor `no_reply`, `close_politely`, and takeover volume so the 40-person desk focuses strictly on high-value saves rather than routine slot confirmations.
