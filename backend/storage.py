"""SQLite persistence layer for conversations, timeline events, idempotency, and brand configs."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import statistics
import threading
from typing import Any
import uuid


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


DEFAULT_BRAND_CONFIG: dict[str, Any] = {
    "tone": "warm_concise",
    "allowed_actions": ["reattempt", "address_update", "prepaid", "rto", "opt_out"],
    "allowed_languages": ["en", "hinglish", "hi", "ta"],
}


class Storage:
    """Thread-safe SQLite store for Dellivery NDR Rescue."""

    def __init__(self, db_path: str = "./data/dellivery.db") -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    awb TEXT NOT NULL,
                    ndr_id TEXT,
                    tms_api_key TEXT NOT NULL,
                    brand TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    language TEXT NOT NULL DEFAULT 'en',
                    status TEXT NOT NULL DEFAULT 'contacted',
                    outcome_action TEXT,
                    outcome_payload_json TEXT,
                    pending_proposal_json TEXT,
                    awaiting_pincode_retry INTEGER NOT NULL DEFAULT 0,
                    customer_name TEXT,
                    customer_phone_masked TEXT,
                    customer_phone_raw TEXT,
                    address_json TEXT,
                    cod_amount REAL DEFAULT 0,
                    payment_mode TEXT DEFAULT 'COD',
                    payment_link TEXT,
                    opted_out INTEGER NOT NULL DEFAULT 0,
                    reminder_sent INTEGER NOT NULL DEFAULT 0,
                    human_takeover INTEGER NOT NULL DEFAULT 0,
                    voice_escalation_triggered INTEGER NOT NULL DEFAULT 0,
                    llm_tokens_used INTEGER NOT NULL DEFAULT 0,
                    whatsapp_messages_count INTEGER NOT NULL DEFAULT 0,
                    cost_inr REAL NOT NULL DEFAULT 0.0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    resolved_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_conv_awb ON conversations(awb);
                CREATE INDEX IF NOT EXISTS idx_conv_status ON conversations(status);

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    text TEXT NOT NULL,
                    masked_text TEXT NOT NULL,
                    language TEXT NOT NULL DEFAULT 'en',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, created_at);

                CREATE TABLE IF NOT EXISTS timeline_events (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    awb TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    idempotency_key TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tl_conv ON timeline_events(conversation_id, created_at);

                CREATE TABLE IF NOT EXISTS idempotency_ledger (
                    idempotency_key TEXT PRIMARY KEY,
                    awb TEXT NOT NULL,
                    action TEXT NOT NULL,
                    status TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS brand_configs (
                    brand TEXT PRIMARY KEY,
                    tone TEXT NOT NULL,
                    allowed_actions_json TEXT NOT NULL,
                    allowed_languages_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create_conversation(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            conv_id = record.get("id") or f"conv_{uuid.uuid4().hex[:12]}"
            now = utc_now_iso()
            self._conn.execute(
                """
                INSERT INTO conversations (
                    id, awb, ndr_id, tms_api_key, brand, reason_code, language, status,
                    outcome_action, outcome_payload_json, pending_proposal_json,
                    awaiting_pincode_retry, customer_name, customer_phone_masked, customer_phone_raw,
                    address_json, cod_amount, payment_mode, payment_link, opted_out,
                    reminder_sent, human_takeover, voice_escalation_triggered,
                    llm_tokens_used, whatsapp_messages_count, cost_inr, created_at, updated_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conv_id,
                    record["awb"],
                    record.get("ndr_id"),
                    record["tms_api_key"],
                    record.get("brand", "Dellivery"),
                    record["reason_code"],
                    record.get("language", "en"),
                    record.get("status", "contacted"),
                    record.get("outcome_action"),
                    json.dumps(record["outcome_payload"]) if record.get("outcome_payload") is not None else None,
                    json.dumps(record["pending_proposal"]) if record.get("pending_proposal") is not None else None,
                    int(bool(record.get("awaiting_pincode_retry", False))),
                    record.get("customer_name", "Customer"),
                    record.get("customer_phone_masked", "[PHONE_REDACTED]"),
                    record.get("customer_phone_raw", ""),
                    json.dumps(record.get("address") or {}),
                    float(record.get("cod_amount") or 0),
                    record.get("payment_mode", "COD"),
                    record.get("payment_link"),
                    int(bool(record.get("opted_out", False))),
                    int(bool(record.get("reminder_sent", False))),
                    int(bool(record.get("human_takeover", False))),
                    int(bool(record.get("voice_escalation_triggered", False))),
                    int(record.get("llm_tokens_used", 0)),
                    int(record.get("whatsapp_messages_count", 0)),
                    float(record.get("cost_inr", 0.0)),
                    now,
                    now,
                    record.get("resolved_at"),
                ),
            )
            self._conn.commit()
            return self.get_conversation(conv_id)  # type: ignore[return-value]

    def get_conversation(self, conv_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
            return self._deserialize_conversation(row) if row else None

    def get_latest_conversation_by_awb(self, awb: str, tms_api_key: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            if tms_api_key:
                row = self._conn.execute(
                    "SELECT * FROM conversations WHERE awb = ? AND tms_api_key = ? ORDER BY created_at DESC LIMIT 1",
                    (awb, tms_api_key),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM conversations WHERE awb = ? ORDER BY created_at DESC LIMIT 1",
                    (awb,),
                ).fetchone()
            return self._deserialize_conversation(row) if row else None

    def update_conversation(self, conv_id: str, **updates: Any) -> dict[str, Any] | None:
        if not updates:
            return self.get_conversation(conv_id)
        json_map = {
            "outcome_payload": "outcome_payload_json",
            "pending_proposal": "pending_proposal_json",
            "address": "address_json",
        }
        bool_fields = {
            "awaiting_pincode_retry",
            "opted_out",
            "reminder_sent",
            "human_takeover",
            "voice_escalation_triggered",
        }
        cols: list[str] = []
        vals: list[Any] = []
        for k, v in updates.items():
            if k in json_map:
                cols.append(f"{json_map[k]} = ?")
                vals.append(json.dumps(v) if v is not None else None)
            elif k in bool_fields:
                cols.append(f"{k} = ?")
                vals.append(int(bool(v)))
            else:
                cols.append(f"{k} = ?")
                vals.append(v)
        cols.append("updated_at = ?")
        vals.append(utc_now_iso())
        vals.append(conv_id)
        with self._lock:
            self._conn.execute(f"UPDATE conversations SET {', '.join(cols)} WHERE id = ?", vals)
            self._conn.commit()
            return self.get_conversation(conv_id)

    def list_conversations(
        self,
        status: str | None = None,
        reason_code: str | None = None,
        brand: str | None = None,
        language: str | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if reason_code:
            clauses.append("reason_code = ?")
            params.append(reason_code)
        if brand:
            clauses.append("brand = ?")
            params.append(brand)
        if language:
            clauses.append("language = ?")
            params.append(language)
        if query:
            clauses.append("(awb LIKE ? OR customer_name LIKE ? OR brand LIKE ?)")
            like = f"%{query}%"
            params.extend([like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM conversations {where} ORDER BY updated_at DESC LIMIT ?",
                [*params, limit],
            ).fetchall()
            return [self._deserialize_conversation(r) for r in rows]

    def add_message(
        self,
        conversation_id: str,
        sender: str,
        text: str,
        masked_text: str,
        language: str = "en",
    ) -> dict[str, Any]:
        msg_id = f"msg_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO messages (id, conversation_id, sender, text, masked_text, language, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (msg_id, conversation_id, sender, text, masked_text, language, now),
            )
            self._conn.commit()
        return {
            "id": msg_id,
            "conversation_id": conversation_id,
            "sender": sender,
            "text": text,
            "masked_text": masked_text,
            "language": language,
            "created_at": now,
        }

    def list_messages(self, conversation_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY rowid ASC",
                (conversation_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def add_timeline_event(
        self,
        conversation_id: str,
        awb: str,
        event_type: str,
        detail: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        ev_id = f"tl_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO timeline_events (id, conversation_id, awb, event_type, detail, idempotency_key, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (ev_id, conversation_id, awb, event_type, detail, idempotency_key, now),
            )
            self._conn.commit()
        return {
            "id": ev_id,
            "conversation_id": conversation_id,
            "awb": awb,
            "event_type": event_type,
            "detail": detail,
            "idempotency_key": idempotency_key,
            "created_at": now,
        }

    def list_timeline(self, conversation_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM timeline_events WHERE conversation_id = ? ORDER BY rowid ASC",
                (conversation_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_idempotent_write(self, idempotency_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM idempotency_ledger WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if not row:
                return None
            out = dict(row)
            out["response"] = json.loads(out.pop("response_json"))
            return out

    def record_idempotent_write(
        self,
        idempotency_key: str,
        awb: str,
        action: str,
        status: str,
        response: dict[str, Any],
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO idempotency_ledger (idempotency_key, awb, action, status, response_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (idempotency_key, awb, action, status, json.dumps(response), utc_now_iso()),
            )
            self._conn.commit()

    def get_brand_config(self, brand: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM brand_configs WHERE brand = ?", (brand,)).fetchone()
            if not row:
                return {"brand": brand, **DEFAULT_BRAND_CONFIG}
            return {
                "brand": row["brand"],
                "tone": row["tone"],
                "allowed_actions": json.loads(row["allowed_actions_json"]),
                "allowed_languages": json.loads(row["allowed_languages_json"]),
                "updated_at": row["updated_at"],
            }

    def list_brand_configs(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM brand_configs ORDER BY brand ASC").fetchall()
            seen = {r["brand"] for r in rows}
            configs = [
                {
                    "brand": r["brand"],
                    "tone": r["tone"],
                    "allowed_actions": json.loads(r["allowed_actions_json"]),
                    "allowed_languages": json.loads(r["allowed_languages_json"]),
                    "updated_at": r["updated_at"],
                }
                for r in rows
            ]
            conv_brands = self._conn.execute("SELECT DISTINCT brand FROM conversations ORDER BY brand ASC").fetchall()
            for row in conv_brands:
                b = row["brand"]
                if b not in seen:
                    configs.append({"brand": b, **DEFAULT_BRAND_CONFIG})
            return configs

    def upsert_brand_config(
        self,
        brand: str,
        tone: str,
        allowed_actions: list[str],
        allowed_languages: list[str],
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO brand_configs (brand, tone, allowed_actions_json, allowed_languages_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(brand) DO UPDATE SET
                    tone = excluded.tone,
                    allowed_actions_json = excluded.allowed_actions_json,
                    allowed_languages_json = excluded.allowed_languages_json,
                    updated_at = excluded.updated_at
                """,
                (brand, tone, json.dumps(allowed_actions), json.dumps(allowed_languages), now),
            )
            self._conn.commit()
        return self.get_brand_config(brand)

    def get_metrics(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM conversations").fetchall()
            total = len(rows)
            contacted = sum(1 for r in rows if r["whatsapp_messages_count"] > 0)
            rescued_actions = {"reattempt", "address_update", "prepaid"}
            rescued = sum(1 for r in rows if r["outcome_action"] in rescued_actions)
            rto = sum(1 for r in rows if r["outcome_action"] == "rto")
            opted_out = sum(1 for r in rows if r["opted_out"])
            escalated = sum(1 for r in rows if r["status"] in {"escalated", "closed_politely"} or r["human_takeover"])
            resolved = sum(1 for r in rows if r["resolved_at"] is not None)

            resolve_secs: list[float] = []
            total_cost = 0.0
            for r in rows:
                total_cost += float(r["cost_inr"] or 0.0)
                if r["resolved_at"] and r["created_at"]:
                    try:
                        t0 = datetime.fromisoformat(r["created_at"])
                        t1 = datetime.fromisoformat(r["resolved_at"])
                        resolve_secs.append(max(0.0, (t1 - t0).total_seconds()))
                    except ValueError:
                        pass

            median_resolve = round(statistics.median(resolve_secs), 2) if resolve_secs else 0.0
            avg_resolve = round(sum(resolve_secs) / len(resolve_secs), 2) if resolve_secs else 0.0
            rescued_pct = round((rescued / contacted) * 100, 1) if contacted else 0.0
            cost_per_rescued = round(total_cost / rescued, 2) if rescued else 0.0
            estimated_savings = rescued * 175  # midpoint of INR 150-200 RTO cost

            return {
                "total_conversations": total,
                "contacted": contacted,
                "resolved": resolved,
                "rescued": rescued,
                "rescued_pct": rescued_pct,
                "rto": rto,
                "opted_out": opted_out,
                "escalated": escalated,
                "median_resolve_seconds": median_resolve,
                "avg_resolve_seconds": avg_resolve,
                "total_cost_inr": round(total_cost, 2),
                "cost_per_rescued_inr": cost_per_rescued,
                "estimated_rto_savings_inr": estimated_savings,
            }

    def _deserialize_conversation(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d.pop("customer_phone_raw", None)
        d["outcome_payload"] = json.loads(d.pop("outcome_payload_json")) if d.get("outcome_payload_json") else None
        d["pending_proposal"] = json.loads(d.pop("pending_proposal_json")) if d.get("pending_proposal_json") else None
        d["address"] = json.loads(d.pop("address_json")) if d.get("address_json") else {}
        for b in ("awaiting_pincode_retry", "opted_out", "reminder_sent", "human_takeover", "voice_escalation_triggered"):
            d[b] = bool(d[b])
        return d
