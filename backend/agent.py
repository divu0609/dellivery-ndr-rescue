"""Conversation orchestrator integrating NLU, safety, brand config, and idempotent TMS write-backs."""

from __future__ import annotations

from typing import Any

from .config import Settings, get_settings
from .nlu import (
    classify_turn,
    optional_llm_classify,
    render_completion_reply,
    render_confirmation_prompt,
    render_opening_message,
    render_static_reply,
    resolve_reattempt_date,
)
from .safety import mask_pii, sanitize_outbound_reply
from .storage import Storage, utc_now_iso
from .tms_client import TMSClient, TMSClientError, build_idempotency_key


class AgentOrchestrator:
    """Drives NDR rescue conversations end-to-end."""

    def __init__(
        self,
        storage: Storage,
        tms_client: TMSClient,
        settings: Settings | None = None,
    ) -> None:
        self.storage = storage
        self.tms = tms_client
        self.settings = settings or get_settings()

    def _calculate_msg_cost(self, is_opening: bool = False, tokens: int = 0) -> float:
        msg_cost = (
            self.settings.whatsapp_template_cost_inr
            if is_opening
            else self.settings.whatsapp_session_cost_inr
        )
        llm_cost = (tokens / 1000.0) * self.settings.llm_cost_per_1k_tokens_inr
        return round(msg_cost + llm_cost, 4)

    async def start_conversation(
        self,
        awb: str,
        tms_api_key: str,
        ndr_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Fetch shipment/NDR from TMS, initialize conversation, and send opening message."""
        ndr = ndr_payload
        if ndr is None:
            res = await self.tms.list_ndr(tms_api_key, status="open", page=1, per_page=1, awb=awb)
            rows = res.get("data", [])
            if not rows:
                res_closed = await self.tms.list_ndr(tms_api_key, status="closed", page=1, per_page=1, awb=awb)
                rows = res_closed.get("data", [])
            if rows:
                ndr = rows[0]

        shipment = await self.tms.get_shipment(tms_api_key, awb)
        if ndr is None:
            timeline = shipment.get("timeline") or []
            reason = timeline[0].get("detail") if timeline else "CUSTOMER_NOT_REACHABLE"
            ndr = {
                "ndr_id": None,
                "awb": awb,
                "brand": shipment.get("brand", "Dellivery"),
                "reason_code": reason,
                "payment_mode": shipment.get("payment_mode", "COD"),
                "cod_amount": shipment.get("cod_amount", 0),
                "customer": {"name": "Customer", "phone": "", "preferred_language": "en"},
                "address": shipment.get("address") or {},
            }

        customer = ndr.get("customer") or {}
        address = ndr.get("address") or shipment.get("address") or {}
        brand = ndr.get("brand") or shipment.get("brand") or "Dellivery"
        brand_cfg = self.storage.get_brand_config(brand)

        pref_lang = customer.get("preferred_language") or "en"
        if pref_lang not in brand_cfg["allowed_languages"]:
            pref_lang = brand_cfg["allowed_languages"][0] if brand_cfg["allowed_languages"] else "en"

        raw_phone = str(customer.get("phone") or "")
        masked_phone = mask_pii(raw_phone, known_phones=[raw_phone]) if raw_phone else "[PHONE_REDACTED]"

        conv = self.storage.create_conversation(
            {
                "awb": awb,
                "ndr_id": ndr.get("ndr_id"),
                "tms_api_key": tms_api_key,
                "brand": brand,
                "reason_code": ndr.get("reason_code", "CUSTOMER_NOT_REACHABLE"),
                "language": pref_lang,
                "status": "opted_out" if shipment.get("opted_out") else "contacted",
                "customer_name": customer.get("name") or "Customer",
                "customer_phone_masked": masked_phone,
                "customer_phone_raw": raw_phone,
                "address": address,
                "cod_amount": ndr.get("cod_amount") or shipment.get("cod_amount") or 0,
                "payment_mode": ndr.get("payment_mode") or shipment.get("payment_mode") or "COD",
                "opted_out": bool(shipment.get("opted_out", False)),
            }
        )
        self.storage.add_timeline_event(
            conv["id"],
            awb,
            "NDR_INGESTED",
            f"Brand={brand}, Reason={conv['reason_code']}, Attempt={ndr.get('attempt_no', 1)}",
        )

        if conv["opted_out"]:
            self.storage.add_timeline_event(conv["id"], awb, "OPTED_OUT_SKIPPED", "Shipment already opted out in TMS")
            return {"conversation_id": conv["id"], "messages": []}

        opening = render_opening_message(
            brand=brand,
            awb=awb,
            reason_code=conv["reason_code"],
            cod_amount=conv["cod_amount"],
            language=pref_lang,
            customer_name=conv["customer_name"],
            tone=brand_cfg["tone"],
        )
        opening = sanitize_outbound_reply(opening, fallback=render_static_reply("no_promise", pref_lang))
        masked_opening = mask_pii(opening, known_phones=[raw_phone], known_addresses=[str(address.get("line1") or "")])

        self.storage.add_message(conv["id"], "agent", opening, masked_opening, pref_lang)
        self.storage.add_timeline_event(conv["id"], awb, "OUTBOUND_WHATSAPP", f"Opening ({pref_lang}): {masked_opening}")
        self.storage.update_conversation(
            conv["id"],
            whatsapp_messages_count=1,
            cost_inr=self._calculate_msg_cost(is_opening=True),
        )
        return {"conversation_id": conv["id"], "messages": [{"text": opening}]}

    async def handle_customer_message(self, conv_id: str, text: str) -> dict[str, Any]:
        """Process one incoming customer message and return outbound agent replies."""
        conv = self.storage.get_conversation(conv_id)
        if conv is None:
            raise KeyError(f"Unknown conversation: {conv_id}")

        addr_line = str((conv.get("address") or {}).get("line1") or "")
        masked_in = mask_pii(text, known_addresses=[addr_line])
        self.storage.add_message(conv_id, "customer", text, masked_in, conv.get("language", "en"))

        if conv["opted_out"]:
            self.storage.add_timeline_event(conv_id, conv["awb"], "OPT_OUT_ENFORCED", "Blocked reply after customer STOP")
            return {"messages": []}

        if conv["human_takeover"]:
            self.storage.add_timeline_event(conv_id, conv["awb"], "CUSTOMER_MSG_DURING_TAKEOVER", masked_in)
            return {"messages": []}

        parsed = classify_turn(text, conv)
        tokens_used = parsed.tokens_used

        # Optional LLM fallback ONLY if deterministic parser hit generic redirect and key is configured
        if parsed.intent == "redirect" and self.settings.llm_provider in {"openai", "gemini"}:
            llm_out, llm_tokens = await optional_llm_classify(
                text=text,
                conv=conv,
                provider=self.settings.llm_provider,
                api_key=self.settings.openai_api_key or self.settings.gemini_api_key,
                model=self.settings.openai_model if self.settings.llm_provider == "openai" else self.settings.gemini_model,
            )
            tokens_used += llm_tokens
            if llm_out and llm_out.get("intent") in {"reattempt", "prepaid", "rto", "opt_out", "close_politely", "no_promise"}:
                parsed.intent = llm_out["intent"]
                if llm_out.get("language") in {"en", "hinglish", "hi", "ta"}:
                    parsed.language = llm_out["language"]
                if parsed.intent == "reattempt" and llm_out.get("day_offset") is not None and llm_out.get("slot"):
                    d, offset, shifted = resolve_reattempt_date(int(llm_out["day_offset"]))
                    parsed.day_offset = offset
                    parsed.target_date = d
                    parsed.slot = llm_out["slot"]
                    parsed.sunday_shifted = shifted

        lang = parsed.language
        brand_cfg = self.storage.get_brand_config(conv["brand"])
        allowed_actions = set(brand_cfg["allowed_actions"])
        replies: list[str] = []

        if parsed.intent == "opt_out":
            await self._execute_opt_out(conv)
            replies.append(render_static_reply("opt_out", lang))

        elif parsed.intent == "close_politely":
            self.storage.update_conversation(
                conv_id,
                language=lang,
                status="closed_politely",
                outcome_action="close_politely",
                human_takeover=True,
                pending_proposal=None,
                resolved_at=utc_now_iso(),
            )
            self.storage.add_timeline_event(
                conv_id, conv["awb"], "CLOSED_POLITELY", "Customer hostile/abusive; closed politely without write-back"
            )
            replies.append(render_static_reply("close_politely", lang))

        elif parsed.intent == "no_promise":
            self.storage.update_conversation(
                conv_id,
                language=lang,
                outcome_action="no_promise",
            )
            self.storage.add_timeline_event(
                conv_id, conv["awb"], "PROMISE_GUARDRAIL", "Refused discount/refund/free delivery request"
            )
            replies.append(render_static_reply("no_promise", lang))

        elif parsed.intent == "confirm" and conv.get("pending_proposal"):
            proposal = conv["pending_proposal"]
            action = proposal["action"]
            if action not in allowed_actions:
                replies.append(render_static_reply("redirect", lang))
            else:
                tms_resp = await self._execute_tms_writeback(conv, proposal)
                self.storage.update_conversation(
                    conv_id,
                    language=lang,
                    status="resolved",
                    outcome_action=action,
                    outcome_payload=proposal,
                    pending_proposal=None,
                    awaiting_pincode_retry=False,
                    payment_mode="PREPAID_PENDING" if action == "prepaid" else conv.get("payment_mode", "COD"),
                    payment_link=tms_resp.get("payment_link"),
                    resolved_at=utc_now_iso(),
                )
                replies.append(render_completion_reply(action, lang, tms_resp, proposal))

        elif parsed.intent == "address_update":
            if "address_update" not in allowed_actions:
                replies.append(render_static_reply("redirect", lang))
            elif not parsed.line1 and not parsed.pincode:
                replies.append(render_static_reply("ask_address_details", lang))
            else:
                pending = conv.get("pending_proposal") or {}
                line1 = parsed.line1 or pending.get("line1") or addr_line
                landmark = parsed.landmark or pending.get("landmark") or ""
                city = (conv.get("address") or {}).get("city") or "Bengaluru"
                pin = parsed.pincode or ""

                valid_pin = len(pin) == 6 and pin.isdigit()
                if valid_pin:
                    try:
                        pin_check = await self.tms.check_pincode(conv["tms_api_key"], pin)
                        valid_pin = bool(pin_check.get("valid") and pin_check.get("serviceable"))
                    except TMSClientError:
                        # Fallback to strict 6-digit validation only if TMS pincode endpoint is down
                        valid_pin = len(pin) == 6 and pin.isdigit()

                if not valid_pin:
                    self.storage.update_conversation(
                        conv_id,
                        language=lang,
                        awaiting_pincode_retry=True,
                        pending_proposal={"action": "address_update", "line1": line1, "landmark": landmark, "city": city},
                    )
                    self.storage.add_timeline_event(
                        conv_id, conv["awb"], "PINCODE_REJECTED", f"Rejected unserviceable/invalid pincode: {pin or 'missing'}"
                    )
                    replies.append(render_static_reply("invalid_pincode", lang, extra=pin or ""))
                else:
                    proposal = {
                        "action": "address_update",
                        "line1": line1,
                        "landmark": landmark,
                        "city": city,
                        "pincode": pin,
                    }
                    self.storage.update_conversation(
                        conv_id,
                        language=lang,
                        awaiting_pincode_retry=False,
                        pending_proposal=proposal,
                    )
                    self.storage.add_timeline_event(
                        conv_id, conv["awb"], "PINCODE_VERIFIED", f"Verified pincode {pin}; awaiting customer confirmation"
                    )
                    replies.append(render_confirmation_prompt(proposal, lang))

        elif parsed.intent == "reattempt":
            if "reattempt" not in allowed_actions:
                replies.append(render_static_reply("redirect", lang))
            elif parsed.day_offset is None or not parsed.slot or not parsed.target_date:
                partial = {
                    "action": "reattempt",
                    "day_offset": parsed.day_offset,
                    "date": parsed.target_date,
                    "slot": parsed.slot,
                }
                self.storage.update_conversation(conv_id, language=lang, pending_proposal=partial)
                replies.append(render_static_reply("ask_slot_or_day", lang))
            else:
                proposal = {
                    "action": "reattempt",
                    "day_offset": parsed.day_offset,
                    "date": parsed.target_date,
                    "slot": parsed.slot,
                }
                self.storage.update_conversation(conv_id, language=lang, pending_proposal=proposal)
                self.storage.add_timeline_event(
                    conv_id,
                    conv["awb"],
                    "REATTEMPT_PROPOSED",
                    f"Proposed {parsed.target_date} ({parsed.slot}); awaiting confirmation",
                )
                replies.append(render_confirmation_prompt(proposal, lang, sunday_shifted=parsed.sunday_shifted))

        elif parsed.intent == "prepaid":
            if "prepaid" not in allowed_actions:
                replies.append(render_static_reply("redirect", lang))
            else:
                proposal = {"action": "prepaid"}
                self.storage.update_conversation(conv_id, language=lang, pending_proposal=proposal)
                self.storage.add_timeline_event(conv_id, conv["awb"], "PREPAID_PROPOSED", "Proposed COD -> Prepaid switch")
                replies.append(render_confirmation_prompt(proposal, lang))

        elif parsed.intent == "rto":
            if "rto" not in allowed_actions:
                replies.append(render_static_reply("redirect", lang))
            else:
                proposal = {"action": "rto", "reason": "Customer refused / cancelled"}
                self.storage.update_conversation(conv_id, language=lang, pending_proposal=proposal)
                self.storage.add_timeline_event(conv_id, conv["awb"], "RTO_PROPOSED", "Proposed RTO confirmation")
                replies.append(render_confirmation_prompt(proposal, lang))

        else:
            self.storage.update_conversation(conv_id, language=lang)
            self.storage.add_timeline_event(conv_id, conv["awb"], "OFFTOPIC_REDIRECTED", "Steered customer back to delivery")
            replies.append(render_static_reply("redirect", lang))

        # Persist sanitized outbound replies and update cost
        out_payload = []
        latest_conv = self.storage.get_conversation(conv_id) or conv
        total_msgs = int(latest_conv.get("whatsapp_messages_count", 0))
        total_tokens = int(latest_conv.get("llm_tokens_used", 0)) + tokens_used
        total_cost = float(latest_conv.get("cost_inr", 0.0))

        for r_text in replies:
            safe_text = sanitize_outbound_reply(r_text, fallback=render_static_reply("no_promise", lang))
            masked_out = mask_pii(safe_text, known_addresses=[addr_line])
            self.storage.add_message(conv_id, "agent", safe_text, masked_out, lang)
            total_msgs += 1
            total_cost += self._calculate_msg_cost(is_opening=False, tokens=tokens_used)
            tokens_used = 0  # charge tokens once
            out_payload.append({"text": safe_text})

        self.storage.update_conversation(
            conv_id,
            whatsapp_messages_count=total_msgs,
            llm_tokens_used=total_tokens,
            cost_inr=round(total_cost, 4),
        )
        return {"messages": out_payload}

    async def _execute_opt_out(self, conv: dict[str, Any]) -> None:
        awb = conv["awb"]
        idem_key = build_idempotency_key(awb, "opt_out", {"conv_id": conv["id"]})
        cached = self.storage.get_idempotent_write(idem_key)
        if cached:
            resp = cached["response"]
        else:
            resp = await self.tms.opt_out(conv["tms_api_key"], awb, idempotency_key=idem_key)
            self.storage.record_idempotent_write(idem_key, awb, "opt_out", "completed", resp)
        self.storage.update_conversation(
            conv["id"],
            opted_out=True,
            status="opted_out",
            outcome_action="opt_out",
            outcome_payload={"action": "opt_out"},
            pending_proposal=None,
            resolved_at=utc_now_iso(),
        )
        self.storage.add_timeline_event(
            conv["id"], awb, "TMS_OPT_OUT", "Customer opted out via STOP; TMS updated", idempotency_key=idem_key
        )

    async def _execute_tms_writeback(self, conv: dict[str, Any], proposal: dict[str, Any]) -> dict[str, Any]:
        awb = conv["awb"]
        action = proposal["action"]
        idem_key = build_idempotency_key(awb, action, proposal)
        cached = self.storage.get_idempotent_write(idem_key)
        if cached:
            self.storage.add_timeline_event(
                conv["id"],
                awb,
                f"TMS_{action.upper()}_DEDUPED",
                "Reused local idempotent write ledger entry (no duplicate TMS write)",
                idempotency_key=idem_key,
            )
            return cached["response"]

        api_key = conv["tms_api_key"]
        if action == "reattempt":
            resp = await self.tms.schedule_reattempt(
                api_key,
                awb,
                date_str=proposal["date"],
                slot=proposal["slot"],
                note="Customer confirmed via WhatsApp",
                idempotency_key=idem_key,
            )
            detail = f"Scheduled {proposal['date']} ({proposal['slot']})"
        elif action == "address_update":
            resp = await self.tms.update_address(
                api_key,
                awb,
                line1=proposal["line1"],
                landmark=proposal.get("landmark", ""),
                city=proposal.get("city", ""),
                pincode=proposal["pincode"],
                idempotency_key=idem_key,
            )
            detail = f"Address updated to pincode {proposal['pincode']}"
        elif action == "prepaid":
            resp = await self.tms.switch_to_prepaid(api_key, awb, idempotency_key=idem_key)
            detail = f"Switched COD to prepaid ({resp.get('payment_link') or 'link issued'})"
        elif action == "rto":
            resp = await self.tms.confirm_rto(
                api_key,
                awb,
                reason=proposal.get("reason", "Customer refused"),
                idempotency_key=idem_key,
            )
            detail = "Confirmed RTO in TMS"
        else:
            raise ValueError(f"Unsupported writeback action: {action}")

        self.storage.record_idempotent_write(idem_key, awb, action, "completed", resp)
        self.storage.add_timeline_event(
            conv["id"],
            awb,
            f"TMS_{action.upper()}",
            detail,
            idempotency_key=idem_key,
        )
        return resp

    async def send_reminder(self, conv_id: str) -> dict[str, Any]:
        """Send exactly one reminder for non-responders, then hand over to ops."""
        conv = self.storage.get_conversation(conv_id)
        if conv is None:
            raise KeyError(f"Unknown conversation: {conv_id}")
        if conv["opted_out"]:
            return {"sent": False, "reason": "Customer opted out"}
        if conv["reminder_sent"]:
            return {"sent": False, "reason": "One reminder limit already reached; escalated to ops"}

        lang = conv.get("language", "en")
        reminder_text = render_static_reply("reminder", lang)
        self.storage.add_message(conv_id, "agent", reminder_text, mask_pii(reminder_text), lang)
        self.storage.update_conversation(
            conv_id,
            reminder_sent=True,
            status="escalated",
            human_takeover=True,
            outcome_action=conv.get("outcome_action") or "no_reply",
            whatsapp_messages_count=int(conv.get("whatsapp_messages_count", 0)) + 1,
            cost_inr=round(float(conv.get("cost_inr", 0.0)) + self._calculate_msg_cost(is_opening=False), 4),
        )
        self.storage.add_timeline_event(
            conv_id,
            conv["awb"],
            "ONE_REMINDER_AND_OPS_HANDOFF",
            "Sent 1 reminder; handed off to Gurugram ops desk",
        )
        return {"sent": True, "text": reminder_text}

    async def trigger_voice_escalation(self, conv_id: str) -> dict[str, Any]:
        """Bonus: prepare & log an outbound AI voice call fallback for non-responding customers."""
        conv = self.storage.get_conversation(conv_id)
        if conv is None:
            raise KeyError(f"Unknown conversation: {conv_id}")
        if conv["opted_out"]:
            return {"triggered": False, "reason": "Customer opted out"}

        lang = conv.get("language", "en")
        script = {
            "en": f"Outbound Voice IVR Script: Calling regarding {conv['brand']} shipment {conv['awb']}. Press 1 for tomorrow morning, 2 for afternoon, 3 to speak with an agent.",
            "hinglish": f"Outbound Voice IVR Script: {conv['brand']} order {conv['awb']} ke liye call. Kal subah ke liye 1 dabayein, dopahar ke liye 2, ya agent se baat karne ke liye 3.",
            "hi": f"आउटबाउंड वॉइस कॉल स्क्रिप्ट: {conv['brand']} ऑर्डर {conv['awb']} के लिए कॉल। कल सुबह के लिए 1 दबाएं, दोपहर के लिए 2 दबाएं।",
            "ta": f"வெளிச்செல்லும் குரல் அழைப்பு: {conv['brand']} ஆர்டர் {conv['awb']}. நாளை காலைக்கு 1 அழுத்தவும், மதியத்திற்கு 2 அழுத்தவும்.",
        }.get(lang, "")

        self.storage.update_conversation(
            conv_id,
            voice_escalation_triggered=True,
            cost_inr=round(float(conv.get("cost_inr", 0.0)) + 1.25, 4),
        )
        self.storage.add_timeline_event(
            conv_id,
            conv["awb"],
            "VOICE_CALL_ESCALATION",
            mask_pii(script),
        )
        return {"triggered": True, "script": script}

    def send_ops_message(self, conv_id: str, text: str) -> dict[str, Any]:
        """Send a human ops desk message during human takeover."""
        conv = self.storage.get_conversation(conv_id)
        if conv is None:
            raise KeyError(f"Unknown conversation: {conv_id}")
        if conv["opted_out"]:
            raise ValueError("Cannot message an opted-out customer")

        addr_line = str((conv.get("address") or {}).get("line1") or "")
        masked = mask_pii(text, known_addresses=[addr_line])
        msg = self.storage.add_message(conv_id, "ops", text, masked, conv.get("language", "en"))
        self.storage.update_conversation(conv_id, human_takeover=True)
        self.storage.add_timeline_event(conv_id, conv["awb"], "OPS_HUMAN_REPLY", f"Ops agent replied: {masked}")
        return msg
