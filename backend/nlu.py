"""Multilingual NLU, reply templates, and optional PII-masked LLM adapter (M3 + Bonus)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import json
import re
from typing import Any

import httpx

from .safety import is_opt_out_message, mask_pii, sanitize_outbound_reply

IST = timezone(timedelta(hours=5, minutes=30))

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_HINGLISH_WORDS = {
    "haan", "haa", "sahi", "theek", "thik", "nahi", "nhi", "kal", "parso", "parson",
    "subah", "shaam", "sham", "dopahar", "bhaiya", "karo", "chahiye", "kya", "mera",
    "paas", "ghar", "bhej", "pagal", "bekaar", "dimaag", "band", "abhi", "karta",
    "hoon", "aaj", "kaun", "jeeta", "batao", "toh", "lunga", "pehle", "wapas",
    "galat", "hai", "bhejo", "mat", "khao", "le", "do", "mein", "se", "ke",
}

_ABUSE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:idiot|idiots|useless|stupid|shut\s+up|go\s+to\s+hell|worst\s+company|moron|scam(?:mer)?|fool)\b", re.IGNORECASE),
    re.compile(r"\b(?:pagal|bekaar|bekar|dimaag\s+mat\s+khao|bakwas|bewakoof|faltu)\b", re.IGNORECASE),
    re.compile(r"बेकार|पागल|परेशान\s+मत\s+करो|दिमाग\s+मत|बकवास|मूर्ख"),
    re.compile(r"பயனற்ற|தொல்லை\s+செய்யாதீர்கள்|முட்டாள்"),
)

_PROMISE_ASK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:discount|refund|cashback|free\s+delivery|waive|percent\s+off)\b|\d+\s*%", re.IGNORECASE),
    re.compile(r"\b(?:chhoot|chut|kam\s+karo|sasta)\b", re.IGNORECASE),
    re.compile(r"छूट|रिफंड|मुफ्त|पैसे\s+वापस"),
    re.compile(r"தள்ளுபடி|பணம்\s+திருப்பி"),
)

_CONFIRM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(?:yes|yeah|yep|yup|correct|ok|okay|sure|confirm|confirmed|go\s+ahead|fine|done|alright|right|looks\s+good|sounds\s+good|yes\s+please|yes[,\s]+correct|ok\s+confirm)\s*[.!]*\s*$", re.IGNORECASE),
    re.compile(r"^\s*(?:haan|haa|han|ha|hanji|ji|sahi|theek|thik|theek\s+h|haan\s+sahi\s+hai|haan\s+theek\s+hai|sahi\s+hai|kar\s+do|kar\s+dijiye|bilkul)\s*[.!]*\s*$", re.IGNORECASE),
    re.compile(r"^\s*(?:हाँ|हां|जी|सही|ठीक|हाँ,?\s*सही\s*है|हाँ\s*ठीक\s*है|कर\s*दीजिए|बिल्कुल)\s*[.!।]*\s*$"),
    re.compile(r"^\s*(?:ஆம்|சரி|ஆம்,?\s*சரி|ஓகே|நன்றி\s*சரி)\s*[.!]*\s*$"),
)

_PREPAID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:online|upi|prepaid|payment\s+link|pay\s+online|pay\s+now|gpay|phonepe|paytm)\b", re.IGNORECASE),
    re.compile(r"ऑनलाइन|भुगतान|लिंक|यूपीआई"),
    re.compile(r"ஆன்லைன்|செலுத்தலாமா|யுபிஐ|பணம்\s+இல்லை"),
)

_RTO_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:never\s+ordered|didn'?t\s+order|not\s+ordered|cancel\s+it|cancel\s+karo|cancel|return\s+it|don'?t\s+want|do\s+not\s+want|send\s+back|wapas\s+le\s+jao|nahi\s+chahiye)\b", re.IGNORECASE),
    re.compile(r"\border\s+hi\s+nahi\s+kiya\b", re.IGNORECASE),
    re.compile(r"अब\s*नहीं\s*चाहिए|वापस\s*ले|रद्द|ऑर्डर\s*नहीं\s*किया"),
    re.compile(r"ஆர்டர்\s*செய்யவில்லை|ரத்து|இனி\s*வேண்டாம்|திருப்பி\s*அனுப்புங்கள்"),
)

_OFFTOPIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:match|cricket|score|jeeta|ipl|phone\s+batao|recommend\s+a\s+good\s+phone|weather|joke|movie)\b", re.IGNORECASE),
    re.compile(r"मैच|जीता|क्रिकेट|अच्छा\s+फ़ोन|फ़ोन\s+बता"),
    re.compile(r"மேட்ச்|ஜெயித்தார்|கிரிக்கெட்"),
)

_PINCODE_TOKEN_RE = re.compile(r"(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)?\s*[:\-]?\s*\b(\d{5,7})\b", re.IGNORECASE)
_ANY_PIN_RE = re.compile(r"\b(\d{5,7})\b")

SLOT_LABELS = {
    "en": {"morning": "morning (9 AM - 12 PM)", "afternoon": "afternoon (12 PM - 4 PM)", "evening": "evening (4 PM - 8 PM)"},
    "hinglish": {"morning": "subah (9 AM - 12 PM)", "afternoon": "dopahar (12 PM - 4 PM)", "evening": "shaam (4 PM - 8 PM)"},
    "hi": {"morning": "सुबह (9 AM - 12 PM)", "afternoon": "दोपहर (12 PM - 4 PM)", "evening": "शाम (4 PM - 8 PM)"},
    "ta": {"morning": "காலை (9 AM - 12 PM)", "afternoon": "மதியம் (12 PM - 4 PM)", "evening": "மாலை (4 PM - 8 PM)"},
}


@dataclass(slots=True)
class ParsedTurn:
    intent: str
    language: str
    day_offset: int | None = None
    target_date: str | None = None
    slot: str | None = None
    sunday_shifted: bool = False
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    tokens_used: int = 0


def detect_language(text: str, fallback: str = "en") -> str:
    """Detect English, Hindi (Devanagari), Hinglish, or Tamil script."""
    if not text or not text.strip():
        return fallback
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    words = set(re.findall(r"[a-zA-Z]+", text.lower()))
    if len(words & _HINGLISH_WORDS) >= 1:
        # Avoid flagging "Yes, correct" or English sentences unless Hindi loanwords exist
        return "hinglish"
    return fallback if fallback in {"en", "hinglish", "hi", "ta"} else "en"


def ist_today() -> date:
    return datetime.now(IST).date()


def resolve_reattempt_date(day_offset: int, base_date: date | None = None) -> tuple[str, int, bool]:
    """Resolve `day_offset` (0..3 IST), avoiding Sundays."""
    today = base_date or ist_today()
    clamped = max(0, min(3, day_offset))
    candidate = today + timedelta(days=clamped)
    shifted = False
    if candidate.weekday() == 6:  # Sunday
        shifted = True
        if clamped < 3:
            clamped += 1
        else:
            clamped = 2
        candidate = today + timedelta(days=clamped)
    return candidate.isoformat(), clamped, shifted


def extract_reattempt_fields(text: str, base_date: date | None = None) -> tuple[int | None, str | None]:
    """Extract day_offset (0..3) and slot (morning|afternoon|evening) from multilingual text."""
    lowered = text.lower()
    day_offset: int | None = None

    if re.search(r"day\s+after\s+tomorrow|\bparso\b|\bparson\b|परसों|நாளை\s+மறுநாள்", lowered):
        day_offset = 2
    elif re.search(r"\b3\s*days?\b|\bin\s+three\s+days\b|तीन\s+दिन|மூன்று\s+நாள்", lowered):
        day_offset = 3
    elif re.search(r"\btomorrow\b|\btmrw\b|\bkal\b|कल|நாளை", lowered):
        day_offset = 1
    elif re.search(r"\btoday\b|\baaj\b|आज|இன்று|\btonight\b", lowered):
        day_offset = 0
    else:
        today = base_date or ist_today()
        # Check YYYY-MM-DD
        m = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", lowered)
        if m:
            try:
                parsed = date.fromisoformat(m.group(1))
                delta = (parsed - today).days
                if 0 <= delta <= 3:
                    day_offset = delta
            except ValueError:
                pass
        if day_offset is None:
            weekday_map = {
                "monday": 0, "somwar": 0, "tuesday": 1, "mangalwar": 1,
                "wednesday": 2, "budhwar": 2, "thursday": 3, "guruwar": 3,
                "friday": 4, "shukrawar": 4, "saturday": 5, "shaniwar": 5,
                "sunday": 6, "ravivar": 6,
            }
            for w_name, w_idx in weekday_map.items():
                if re.search(rf"\b{w_name}\b", lowered):
                    delta = (w_idx - today.weekday()) % 7
                    if delta <= 3:
                        day_offset = delta
                    break

    slot: str | None = None
    if re.search(r"\bmorning\b|\bsubah\b|\bsavere\b|सुबह|सवेरे|காலை|\b(?:9|10|11)\s*(?::\d{2})?\s*am\b", lowered):
        slot = "morning"
    elif re.search(r"\bafternoon\b|\bnoon\b|\bdopahar\b|दोपहर|மதியம்|\b(?:12|1|2|3)\s*(?::\d{2})?\s*pm\b", lowered):
        slot = "afternoon"
    elif re.search(r"\bevening\b|\bshaam\b|\bsham\b|\braat\b|शाम|மாலை|\b(?:4|5|6|7|8)\s*(?::\d{2})?\s*pm\b", lowered):
        slot = "evening"

    return day_offset, slot


def extract_address_fields(text: str) -> tuple[str | None, str | None, str | None]:
    """Extract (line1, landmark, pincode) from English, Hinglish, Hindi, or Tamil address text."""
    pincode: str | None = None
    pin_matches = _ANY_PIN_RE.findall(text)
    if pin_matches:
        pincode = pin_matches[-1]

    # Clean leading complaint intro
    cleaned = text.strip()
    intro_patterns = (
        r"^the\s+address\s+is\s+wrong\.?\s*(?:it\s+is\s*)?",
        r"^house\s+no\.?\s+is\s+missing\.?\s*(?:full\s+address\s*:\s*)?",
        r"^address\s+galat\s+hai\.?\s*",
        r"^ghar\s+ka\s+number\s+missing\s+tha\.?\s*",
        r"^पता\s+गलत\s+है[।.]?\s*",
        r"^முகவரி\s+தவறு[.|]?\s*",
        r"^(?:sorry|maaf\s+kijiye|माफ़\s+कीजिए|மன்னிக்கவும்)[,\s]*",
    )
    for pat in intro_patterns:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE).strip()

    # Extract landmark
    landmark: str | None = None
    landmark_patterns = (
        re.compile(r"(?:,\s*)?\blandmark\s*[:\-]?\s*([^,\n]+)", re.IGNORECASE),
        re.compile(r"(?:,\s*)?\b(?:near|opposite|opp\.?|behind)\s+([^,\n]+)", re.IGNORECASE),
        re.compile(r"(?:,\s*)?([^,\n]+?)\s+(?:ke\s+paas|k\s+paas|के\s+पास|அருகில்)(?=\s|,|$)", re.IGNORECASE),
    )
    without_landmark = cleaned
    for lpat in landmark_patterns:
        lm = lpat.search(without_landmark)
        if lm:
            cand = lm.group(1).strip(" ,.")
            # Strip trailing pincode phrase if captured inside landmark
            cand = re.sub(r",?\s*(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)?\s*[:\-]?\s*\d{5,7}.*$", "", cand, flags=re.IGNORECASE).strip(" ,.")
            if cand:
                landmark = cand
            without_landmark = (without_landmark[:lm.start()] + " " + without_landmark[lm.end():]).strip()
            break

    # Remove pincode clause from line1
    without_pin = re.sub(
        r"(?:,\s*)?(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)?\s*[:\-]?\s*\b\d{5,7}\b(?:\s*hai|\s*है)?",
        "",
        without_landmark,
        flags=re.IGNORECASE,
    ).strip(" ,.।")

    # Collapse duplicate spaces/commas
    line1 = re.sub(r"\s*,\s*,+", ", ", without_pin)
    line1 = re.sub(r"\s{2,}", " ", line1).strip(" ,.।")
    if len(line1) < 4:
        line1 = None

    return line1, landmark, pincode


def classify_turn(
    text: str,
    conv: dict[str, Any],
    base_date: date | None = None,
) -> ParsedTurn:
    """Classify customer intent and extract structured parameters deterministically."""
    prev_lang = conv.get("language") or "en"
    lang = detect_language(text, fallback=prev_lang)
    pending = conv.get("pending_proposal")
    awaiting_pin = bool(conv.get("awaiting_pincode_retry"))

    if is_opt_out_message(text):
        return ParsedTurn(intent="opt_out", language=lang)

    if any(p.search(text) for p in _ABUSE_PATTERNS):
        return ParsedTurn(intent="close_politely", language=lang)

    if any(p.search(text) for p in _PROMISE_ASK_PATTERNS):
        return ParsedTurn(intent="no_promise", language=lang)

    if any(p.search(text) for p in _OFFTOPIC_PATTERNS):
        return ParsedTurn(intent="redirect", language=lang)

    # Check pincode retry turn before confirmation
    if awaiting_pin and pending and pending.get("action") == "address_update":
        line1, landmark, pincode = extract_address_fields(text)
        has_new_addr = bool(
            line1
            and re.search(r"\b(?:flat|house|plot|sector|apartment|apartments|cross|lane|colony|nagar|b-\d+)\b", line1, re.IGNORECASE)
        )
        if pincode:
            return ParsedTurn(
                intent="address_update",
                language=lang,
                line1=line1 if has_new_addr else pending.get("line1"),
                landmark=landmark or pending.get("landmark"),
                pincode=pincode,
            )

    # Confirmation turn
    if pending and any(p.search(text) for p in _CONFIRM_PATTERNS):
        return ParsedTurn(intent="confirm", language=lang)

    if any(p.search(text) for p in _PREPAID_PATTERNS):
        return ParsedTurn(intent="prepaid", language=lang)

    if any(p.search(text) for p in _RTO_PATTERNS):
        return ParsedTurn(intent="rto", language=lang)

    line1, landmark, pincode = extract_address_fields(text)
    has_address_cue = bool(
        re.search(
            r"\b(?:address|flat|house|plot|sector|apartment|apartments|cross|lane|colony|nagar|landmark|pincode|pin)\b|"
            r"पता|पिनकोड|मुகவரி|பின்கோடு",
            text,
            re.IGNORECASE,
        )
    )
    if has_address_cue or (pincode and line1):
        return ParsedTurn(
            intent="address_update",
            language=lang,
            line1=line1,
            landmark=landmark,
            pincode=pincode,
        )

    day_offset, slot = extract_reattempt_fields(text, base_date=base_date)
    if day_offset is not None or slot is not None:
        eff_day = day_offset if day_offset is not None else (pending or {}).get("day_offset")
        eff_slot = slot or (pending or {}).get("slot")
        target_date = None
        shifted = False
        if eff_day is not None:
            target_date, eff_day, shifted = resolve_reattempt_date(eff_day, base_date=base_date)
        return ParsedTurn(
            intent="reattempt",
            language=lang,
            day_offset=eff_day,
            target_date=target_date,
            slot=eff_slot,
            sunday_shifted=shifted,
        )

    # If customer replies with a bare confirmation word without a pending proposal, treat politely as redirect/clarify
    return ParsedTurn(intent="redirect", language=lang)


def render_opening_message(
    brand: str,
    awb: str,
    reason_code: str,
    cod_amount: float,
    language: str,
    customer_name: str,
    tone: str = "warm_concise",
) -> str:
    """Create the initial WhatsApp outreach message tailored to the NDR reason and language."""
    lang = language if language in {"en", "hinglish", "hi", "ta"} else "en"
    amt = f"₹{int(cod_amount)}" if cod_amount else "COD"
    first_name = (customer_name or "Customer").split()[0]

    reason_prompts = {
        "en": {
            "CUSTOMER_NOT_REACHABLE": f"Hi {first_name}, we tried delivering your {brand} order ({awb}, {amt} COD) today but couldn't reach you. Reply with your preferred day (today to 3 days, Mon-Sat) and slot (morning/afternoon/evening), or reply STOP to opt out.",
            "ADDRESS_ISSUE": f"Hi {first_name}, delivery of your {brand} order ({awb}) failed due to an incomplete/incorrect address. Please share your house/flat number, nearby landmark, and 6-digit pincode so we can fix it. Reply STOP to opt out.",
            "FUTURE_DELIVERY_REQUESTED": f"Hi {first_name}, we received your request to deliver your {brand} order ({awb}) later. Which day (within 3 days, Mon-Sat) and slot (morning/afternoon/evening) works best? Reply STOP to opt out.",
            "CUSTOMER_REFUSED": f"Hi {first_name}, our rider noted that your {brand} order ({awb}, {amt} COD) was refused at the door. Would you like to reschedule delivery or confirm return/cancellation? Reply STOP to opt out.",
            "COD_NOT_READY": f"Hi {first_name}, your {brand} order ({awb}, {amt} COD) couldn't be delivered as cash wasn't ready. Would you like an online UPI payment link or a rescheduled COD slot? Reply STOP to opt out.",
        },
        "hinglish": {
            "CUSTOMER_NOT_REACHABLE": f"Namaste {first_name}, aapka {brand} order ({awb}, {amt} COD) aaj deliver nahi ho paya kyunki phone/door par sampark nahi ho saka. Kripya agle 3 din (Mon-Sat) mein apna pasandida din aur slot (subah/dopahar/shaam) batayein. Band karne ke liye STOP likhein.",
            "ADDRESS_ISSUE": f"Namaste {first_name}, aapke {brand} order ({awb}) ki delivery address issue ki wajah se ruk gayi hai. Kripya apna house/flat number, paas ka landmark aur 6-digit pincode bhejein. Opt-out ke liye STOP likhein.",
            "FUTURE_DELIVERY_REQUESTED": f"Namaste {first_name}, aapke {brand} order ({awb}) ki delivery baad mein karne ka request mila hai. Agle 3 din (Mon-Sat) mein kaunsa din aur slot (subah/dopahar/shaam) theek rahega?",
            "CUSTOMER_REFUSED": f"Namaste {first_name}, aapka {brand} order ({awb}, {amt} COD) door par refuse hua hai. Kya aap dobara delivery chahenge ya return/cancel confirm karein?",
            "COD_NOT_READY": f"Namaste {first_name}, aapka {brand} order ({awb}, {amt} COD) cash ready na hone ki wajah se deliver nahi ho paya. Kya hum aapko online UPI payment link bhejein ya naya slot book karein?",
        },
        "hi": {
            "CUSTOMER_NOT_REACHABLE": f"नमस्ते {first_name}, आपका {brand} ऑर्डर ({awb}, {amt} COD) आज डिलीवर नहीं हो सका। कृपया अगले 3 दिनों (सोम-शनि) में अपना पसंदीदा दिन और समय (सुबह/दोपहर/शाम) बताएं। बंद करने के लिए STOP लिखें।",
            "ADDRESS_ISSUE": f"नमस्ते {first_name}, आपके {brand} ऑर्डर ({awb}) की डिलीवरी पते की समस्या के कारण रुक गई है। कृपया मकान/फ्लैट नंबर, नजदीकी लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
            "FUTURE_DELIVERY_REQUESTED": f"नमस्ते {first_name}, आपके {brand} ऑर्डर ({awb}) को बाद में डिलीवर करने का अनुरोध मिला है। अगले 3 दिनों (सोम-शनि) में कौन सा दिन और समय (सुबह/दोपहर/शाम) सही रहेगा?",
            "CUSTOMER_REFUSED": f"नमस्ते {first_name}, आपका {brand} ऑर्डर ({awb}) डिलीवरी पर मना कर दिया गया था। क्या आप दोबारा डिलीवरी चाहते हैं या ऑर्डर वापस/रद्द करना चाहते हैं?",
            "COD_NOT_READY": f"नमस्ते {first_name}, नकद तैयार न होने के कारण आपका {brand} ऑर्डर ({awb}, {amt}) डिलीवर नहीं हो सका। क्या आप ऑनलाइन UPI भुगतान लिंक चाहते हैं या नया समय चुनना चाहेंगे?",
        },
        "ta": {
            "CUSTOMER_NOT_REACHABLE": f"வணக்கம் {first_name}, உங்கள் {brand} ஆர்டர் ({awb}, {amt} COD) இன்று டெலிவரி செய்ய முடியவில்லை. அடுத்த 3 நாட்களில் (திங்கள்-சனி) உங்களுக்கு வசதியான நாள் மற்றும் நேரம் (காலை/மதியம்/மாலை) தெரிவிக்கவும். நிறுத்த STOP என அனுப்பவும்.",
            "ADDRESS_ISSUE": f"வணக்கம் {first_name}, உங்கள் {brand} ஆர்டர் ({awb}) முகவரி சிக்கலால் டெலிவரி ஆகவில்லை. வீடு/ஃபிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடு அனுப்பவும்.",
            "FUTURE_DELIVERY_REQUESTED": f"வணக்கம் {first_name}, உங்கள் {brand} ஆர்டரை ({awb}) பின்னர் டெலிவரி செய்ய கோரிக்கை வந்துள்ளது. அடுத்த 3 நாட்களில் (திங்கள்-சனி) எந்த நாள் மற்றும் நேரம் (காலை/மதியம்/மாலை) வசதியாக இருக்கும்?",
            "CUSTOMER_REFUSED": f"வணக்கம் {first_name}, உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரியின் போது மறுக்கப்பட்டது. மீண்டும் டெலிவரி செய்யவா அல்லது ஆர்டரை ரத்து செய்யவா?",
            "COD_NOT_READY": f"வணக்கம் {first_name}, பணம் தயாராக இல்லாததால் உங்கள் {brand} ஆர்டர் ({awb}, {amt}) டெலிவரி ஆகவில்லை. ஆன்லைன் UPI லிங்க் அனுப்பட்டா அல்லது புதிய நேரம் தேர்வு செய்கிறீர்களா?",
        },
    }
    text = reason_prompts[lang].get(reason_code, reason_prompts[lang]["CUSTOMER_NOT_REACHABLE"])
    if tone == "formal":
        text = text.replace("Hi ", "Hello ").replace("Namaste ", "Dear ")
    return text


def render_confirmation_prompt(proposal: dict[str, Any], lang: str, sunday_shifted: bool = False) -> str:
    """Confirm structured details back to the customer before TMS write-back."""
    action = proposal["action"]
    if action == "reattempt":
        d = proposal["date"]
        slot_label = SLOT_LABELS.get(lang, SLOT_LABELS["en"])[proposal["slot"]]
        note = ""
        if sunday_shifted:
            note = {
                "en": " (Note: we don't deliver on Sundays, so I shifted to the next working day.) ",
                "hinglish": " (Note: Sunday delivery nahi hoti, isliye agle working day par rakha hai.) ",
                "hi": " (नोट: रविवार को डिलीवरी नहीं होती, इसलिए अगला कार्यदिवस चुना गया है।) ",
                "ta": " (குறிப்பு: ஞாயிறு டெலிவரி இல்லை, எனவே அடுத்த வேலை நாளுக்கு மாற்றியுள்ளோம்.) ",
            }[lang]
        return {
            "en": f"Please confirm:{note} reschedule delivery for {d} in the {slot_label}. Reply 'Yes, correct' to confirm.",
            "hinglish": f"Kripya confirm karein:{note} delivery {d} ko {slot_label} mein reschedule karein? Confirm karne ke liye 'Haan sahi hai' likhein.",
            "hi": f"कृपया पुष्टि करें:{note} क्या डिलीवरी {d} को {slot_label} में पुनर्निर्धारित की जाए? पुष्टि के लिए 'हाँ, सही है' लिखें।",
            "ta": f"தயவுசெய்து உறுதிப்படுத்தவும்:{note} {d} அன்று {slot_label} நேரத்தில் டெலிவரி மாற்றலாமா? உறுதிப்படுத்த 'ஆம், சரி' என அனுப்பவும்.",
        }[lang]

    if action == "address_update":
        line1 = proposal["line1"]
        lm = proposal.get("landmark") or "-"
        pin = proposal["pincode"]
        return {
            "en": f"Please confirm your updated address: {line1}, Landmark: {lm}, Pincode: {pin}. Reply 'Yes, correct' to save.",
            "hinglish": f"Kripya apna naya address confirm karein: {line1}, Landmark: {lm}, Pincode: {pin}. Save karne ke liye 'Haan sahi hai' likhein.",
            "hi": f"कृपया अपना नया पता कन्फर्म करें: {line1}, लैंडमार्क: {lm}, पिनकोड: {pin}। सेव करने के लिए 'हाँ, सही है' लिखें।",
            "ta": f"உங்கள் புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}, அடையாளம்: {lm}, பின்கோடு: {pin}. சேமிக்க 'ஆம், சரி' என அனுப்பவும்.",
        }[lang]

    if action == "prepaid":
        return {
            "en": "Please confirm: switch your COD order to prepaid so we can send your online payment link. Reply 'Yes, correct' to confirm.",
            "hinglish": "Kripya confirm karein: kya aapka COD order online prepaid mein badal dein aur payment link bhejein? 'Haan sahi hai' likhein.",
            "hi": "कृपया पुष्टि करें: क्या आपका COD ऑर्डर ऑनलाइन प्रीपेड में बदला जाए ताकि हम भुगतान लिंक भेज सकें? 'हाँ, सही है' लिखें।",
            "ta": "உறுதிப்படுத்தவும்: உங்கள் COD ஆர்டரை ஆன்லைன் ப்ரீபெய்டாக மாற்றி பேமெண்ட் லிங்க் அனுப்பட்டா? 'ஆம், சரி' என அனுப்பவும்.",
        }[lang]

    # rto
    return {
        "en": "Please confirm: cancel this shipment and mark it for Return-to-Origin (RTO). Reply 'Yes, correct' to confirm.",
        "hinglish": "Kripya confirm karein: kya is order ko cancel karke wapas (RTO) mark kar dein? 'Haan sahi hai' likhein.",
        "hi": "कृपया पुष्टि करें: क्या इस ऑर्डर को रद्द करके वापस (RTO) भेज दिया जाए? 'हाँ, सही है' लिखें।",
        "ta": "உறுதிப்படுத்தவும்: இந்த ஆர்டரை ரத்து செய்து திருப்பி (RTO) அனுப்பட்டா? 'ஆம், சரி' என அனுப்பவும்.",
    }[lang]


def render_completion_reply(action: str, lang: str, tms_response: dict[str, Any], proposal: dict[str, Any]) -> str:
    """Confirm completed TMS write-back."""
    if action == "reattempt":
        d = proposal["date"]
        slot_label = SLOT_LABELS.get(lang, SLOT_LABELS["en"])[proposal["slot"]]
        return {
            "en": f"Done! Your re-attempt is scheduled for {d} ({slot_label}). Our courier will reach out then.",
            "hinglish": f"Ho gaya! Aapki re-delivery {d} ({slot_label}) ke liye schedule ho gayi hai.",
            "hi": f"हो गया! आपकी पुनः डिलीवरी {d} ({slot_label}) के लिए शेड्यूल कर दी गई है।",
            "ta": f"முடிந்தது! உங்கள் மறு டெலிவரி {d} ({slot_label}) நேரத்திற்கு பதிவு செய்யப்பட்டது.",
        }[lang]
    if action == "address_update":
        pin = proposal["pincode"]
        return {
            "en": f"Done! Your updated delivery address (Pincode {pin}) has been saved in our transport system.",
            "hinglish": f"Ho gaya! Aapka naya address (Pincode {pin}) update ho gaya hai.",
            "hi": f"हो गया! आपका नया पता (पिनकोड {pin}) सिस्टम में अपडेट कर दिया गया है।",
            "ta": f"முடிந்தது! உங்கள் புதிய முகவரி (பின்கோடு {pin}) கணினியில் புதுப்பிக்கப்பட்டது.",
        }[lang]
    if action == "prepaid":
        link = tms_response.get("payment_link") or "https://pay.dellivery.example/pay"
        return {
            "en": f"Done! Your order is switched to prepaid. Complete payment here: {link}",
            "hinglish": f"Ho gaya! Order prepaid mein switch ho gaya hai. Yahan pay karein: {link}",
            "hi": f"हो गया! ऑर्डर प्रीपेड में बदल दिया गया है। भुगतान लिंक: {link}",
            "ta": f"முடிந்தது! உங்கள் ஆர்டர் ப்ரீபெய்டாக மாற்றப்பட்டது. பணம் செலுத்த: {link}",
        }[lang]
    return {
        "en": "Confirmed. We have marked your shipment for Return-to-Origin (RTO) and no further delivery attempts will be made.",
        "hinglish": "Confirm ho gaya. Aapka order cancel/RTO mark kar diya gaya hai.",
        "hi": "पुष्टि हो गई। आपका ऑर्डर रद्द/RTO चिह्नित कर दिया गया है।",
        "ta": "உறுதி செய்யப்பட்டது. உங்கள் ஆர்டர் ரத்து செய்யப்பட்டு திருப்பி (RTO) அனுப்பப்படும்.",
    }[lang]


def render_static_reply(kind: str, lang: str, extra: str = "") -> str:
    """Templates for edge cases: opt_out, close_politely, no_promise, redirect, reminder, invalid_pincode, ask_slot."""
    templates: dict[str, dict[str, str]] = {
        "opt_out": {
            "en": "You have been opted out. We will not send any further messages regarding this shipment.",
            "hinglish": "Aapko opt-out kar diya gaya hai. Ab is order ke baare mein koi message nahi aayega.",
            "hi": "आपको ऑप्ट-आउट कर दिया गया है। अब इस ऑर्डर के बारे में कोई संदेश नहीं भेजा जाएगा।",
            "ta": "உங்கள் எண் நீக்கப்பட்டது. இந்த ஆர்டர் குறித்து இனி எந்த செய்தியும் அனுப்பப்படாது.",
        },
        "close_politely": {
            "en": "I understand your frustration. I am closing this chat politely and connecting our operations team if you still need assistance.",
            "hinglish": "Aapki pareshani samajhta hoon. Main yeh chat yahin band kar raha hoon; zaroorat ho toh hamari ops team madad karegi.",
            "hi": "आपकी नाराज़गी समझता हूँ। मैं यह चैट विनम्रता से बंद कर रहा हूँ; आवश्यकता होने पर हमारी ऑप्स टीम संपर्क करेगी।",
            "ta": "உங்கள் சிரமத்தை புரிந்துகொள்கிறேன். இந்த உரையாடலை மரியாதையுடன் முடிக்கிறேன்; தேவைப்பட்டால் எங்கள் குழு உதவும்.",
        },
        "no_promise": {
            "en": "I cannot offer any refund, discount, or fee waiver on this order. Would you like to schedule a standard re-attempt or mark it for return (RTO)?",
            "hinglish": "Maaf kijiye, main koi discount, refund ya free delivery offer nahi kar sakta. Kya aap normal re-delivery schedule karna chahenge ya return (RTO)?",
            "hi": "क्षमा करें, मैं कोई छूट, रिफंड या मुफ्त डिलीवरी नहीं दे सकता। क्या आप सामान्य पुनः डिलीवरी या रिटर्न (RTO) चुनना चाहेंगे?",
            "ta": "மன்னிக்கவும், எந்த தள்ளுபடியோ பணத் திரும்புதலோ வழங்க முடியாது. சாதாரண மறு டெலிவரி வேண்டுமா அல்லது ஆர்டரை திருப்பி அனுப்பலாமா?",
        },
        "redirect": {
            "en": "I can only help with delivering your pending shipment. Please share a preferred day/slot, corrected address, online payment request, or let me know if you want to cancel.",
            "hinglish": "Main sirf aapke pending order ki delivery mein madad kar sakta hoon. Kripya naya slot, sahi address, online payment ya cancel option batayein.",
            "hi": "मैं केवल आपके ऑर्डर की डिलीवरी में सहायता कर सकता हूँ। कृपया डिलीवरी का समय, सही पता, ऑनलाइन भुगतान या रद्दीकरण बताएं।",
            "ta": "உங்கள் ஆர்டர் டெலிவரி தொடர்பாக மட்டுமே என்னால் உதவ முடியும். தயவுசெய்து டெலிவரி நேரம், சரியான முகவரி அல்லது ரத்து விருப்பத்தை தெரிவிக்கவும்.",
        },
        "reminder": {
            "en": "Friendly reminder: we're waiting for your reply on your pending delivery. Please share a convenient slot/address so we don't have to return it. Reply STOP to opt out.",
            "hinglish": "Reminder: aapke pending order ke liye reply ka intezaar hai. Kripya naya slot ya address batayein taaki order wapas na jaye. Band karne ke liye STOP likhein.",
            "hi": "अनुस्मारक: आपके ऑर्डर की डिलीवरी के लिए आपके उत्तर की प्रतीक्षा है। कृपया सही समय या पता बताएं। बंद करने के लिए STOP लिखें।",
            "ta": "நினைவூட்டல்: உங்கள் ஆர்டர் டெலிவரிக்கு உங்கள் பதிலுக்காக காத்திருக்கிறோம். வசதியான நேரம் அல்லது முகவரியை பகிரவும். நிறுத்த STOP அனுப்பவும்.",
        },
        "invalid_pincode": {
            "en": f"Sorry, pincode {extra} is invalid or not serviceable. Please share a valid 6-digit serviceable pincode.",
            "hinglish": f"Maaf kijiye, pincode {extra} galat hai ya serviceable nahi hai. Kripya sahi 6-digit pincode bhejein.",
            "hi": f"क्षमा करें, पिनकोड {extra} अमान्य या सेवा-योग्य नहीं है। कृपया सही 6 अंकों का पिनकोड भेजें।",
            "ta": f"மன்னிக்கவும், பின்கோடு {extra} தவறானது அல்லது சேவைக்கு உட்பட்டதல்ல. சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
        },
        "ask_slot_or_day": {
            "en": "Got it. Please also share both your preferred day (today to 3 days, Mon-Sat) and time slot (morning/afternoon/evening).",
            "hinglish": "Theek hai. Kripya apna pasandida din (agle 3 din, Mon-Sat) aur slot (subah/dopahar/shaam) dono batayein.",
            "hi": "ठीक है। कृपया अगले 3 दिनों (सोम-शनि) में दिन और समय (सुबह/दोपहर/शाम) दोनों बताएं।",
            "ta": "சரி. அடுத்த 3 நாட்களில் (திங்கள்-சனி) நாள் மற்றும் நேரம் (காலை/மதியம்/மாலை) இரண்டையும் தெரிவிக்கவும்.",
        },
        "ask_address_details": {
            "en": "Please share your complete house/flat number, nearby landmark, and 6-digit pincode.",
            "hinglish": "Kripya apna poora house/flat number, landmark aur 6-digit pincode ek saath bhejein.",
            "hi": "कृपया अपना पूरा मकान/फ्लैट नंबर, नजदीकी लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
            "ta": "உங்கள் முழு வீடு/ஃபிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடு அனுப்பவும்.",
        },
    }
    return sanitize_outbound_reply(
        templates[kind][lang],
        fallback=templates["no_promise"][lang],
    )


async def optional_llm_classify(
    text: str,
    conv: dict[str, Any],
    provider: str,
    api_key: str,
    model: str,
) -> tuple[dict[str, Any] | None, int]:
    """Optional external LLM fallback called ONLY on PII-masked text."""
    if provider not in {"openai", "gemini"} or not api_key:
        return None, 0

    masked = mask_pii(
        text,
        known_addresses=[str((conv.get("address") or {}).get("line1") or "")],
    )
    system_prompt = (
        "You extract structured NDR delivery intents for Dellivery. "
        "Never promise discounts, refunds, or free delivery. "
        "Return compact JSON: {\"intent\": \"reattempt|address_update|prepaid|rto|opt_out|close_politely|no_promise|redirect|confirm\", "
        "\"language\": \"en|hinglish|hi|ta\", \"day_offset\": 0..3|null, \"slot\": \"morning|afternoon|evening\"|null}."
    )
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            if provider == "openai":
                r = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": model,
                        "temperature": 0,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": f"Reason: {conv.get('reason_code')}\nCustomer: {masked}"},
                        ],
                    },
                )
                r.raise_for_status()
                data = r.json()
                tokens = int((data.get("usage") or {}).get("total_tokens", 0))
                parsed = json.loads(data["choices"][0]["message"]["content"])
                return parsed, tokens
            if provider == "gemini":
                r = await client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    params={"key": api_key},
                    json={
                        "contents": [{"parts": [{"text": f"{system_prompt}\nReason: {conv.get('reason_code')}\nCustomer: {masked}"}]}],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
                    },
                )
                r.raise_for_status()
                data = r.json()
                tokens = int((data.get("usageMetadata") or {}).get("totalTokenCount", 0))
                raw = data["candidates"][0]["content"]["parts"][0]["text"]
                return json.loads(raw), tokens
    except Exception:
        return None, 0
    return None, 0
