"""Deterministic intent classification, entity extraction, and safety-first chat planner."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from app.domain.gold import calculate_gold_quantity
from app.domain.money import InvalidAmountError, format_grams, format_inr, parse_inr_amount
from app.domain.safety import detect_off_topic, detect_prompt_injection

_HINGLISH_TOKENS = frozenset(
    {
        "sona",
        "kya",
        "abhi",
        "kharid",
        "kharido",
        "kharidna",
        "khareedna",
        "chahiye",
        "kitna",
        "kitne",
        "mein",
        "me",
        "hai",
        "haan",
        "nahi",
        "bhai",
        "sahi",
        "batao",
        "kar",
        "karo",
        "roko",
        "band",
        "mahine",
        "roz",
        "rupaye",
        "maa",
        "mummy",
    }
)

_CONFIRM_WORDS = frozenset({"yes", "y", "confirm", "proceed", "ok", "okay", "haan", "ha", "sure"})
_CANCEL_WORDS = frozenset({"no", "n", "cancel", "stop", "nahi", "abort", "nevermind"})

_NEG_WORD_NUM = re.compile(
    r"\b(?:negative|minus)\s+([\d,]+(?:\.\d+)?)\b",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_ORDINAL_DAY_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.IGNORECASE)
_WEIGHT_TOKEN_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:g|gm|gms|gram|grams)\b", re.IGNORECASE)
_PERCENT_TOKEN_RE = re.compile(r"\b\d+(?:\.\d+)?%")
_DAY_NUM_RE = re.compile(r"\bday\s+\d+\b", re.IGNORECASE)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9-])(-?[\d,]+(?:\.\d+)?)\b")


@dataclass(frozen=True)
class ConversationTurnInput:
    user_id: str
    message: str
    price_per_gram_inr: Decimal | None
    price_source: str | None
    price_timestamp: str | None
    min_purchase_inr: Decimal
    max_txn_inr: Decimal
    pending_action: dict[str, Any] | None = None
    active_sips: list[dict[str, Any]] = ()
    paused_sips: list[dict[str, Any]] = ()
    today: date | None = None


@dataclass(frozen=True)
class ConversationTurnPlan:
    intent: str
    language: str
    response_text: str
    action_taken: str
    next_step: str
    extracted_entities: dict[str, Any]
    pending_action: dict[str, Any] | None
    execute_action: dict[str, Any] | None


_DEVANAGARI_MAP: tuple[tuple[str, str], ...] = (
    ("सोना", " sona "),
    ("गोल्ड", " gold "),
    ("रुपये", " rs "),
    ("रुपए", " rs "),
    ("कितना", " kitna "),
    ("कितने", " kitna "),
    ("खरीदना", " kharidna "),
    ("खरीदने", " kharidna "),
    ("खरीद", " kharid "),
    ("खरीदो", " kharido "),
    ("मिलेगा", " milega "),
    ("भाव", " price "),
    ("कीमत", " price "),
    ("रेट", " rate "),
)


def _normalize_indic_text(text: str) -> str:
    out = text
    for src, dst in _DEVANAGARI_MAP:
        if src in out:
            out = out.replace(src, dst)
    return re.sub(r"\s+", " ", out).strip()


def _detect_language(text: str) -> str:
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return "hinglish"
    tokens = set(re.findall(r"[a-z]+", text.lower()))
    return "hinglish" if tokens & _HINGLISH_TOKENS else "en"


def _extract_raw_amount_strings(text: str) -> list[str]:
    cleaned = _NEG_WORD_NUM.sub(lambda m: f"-{m.group(1)}", text)
    cleaned = _ISO_DATE_RE.sub(" ", cleaned)
    cleaned = _ORDINAL_DAY_RE.sub(" ", cleaned)
    cleaned = _WEIGHT_TOKEN_RE.sub(" ", cleaned)
    cleaned = _PERCENT_TOKEN_RE.sub(" ", cleaned)
    cleaned = _DAY_NUM_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\b(?:rs\.?|inr|₹)\s*", "", cleaned, flags=re.IGNORECASE)
    matches = _NUMBER_RE.findall(cleaned)
    return [m.replace(",", "") for m in matches]


def _extract_frequency(text: str) -> str | None:
    lower = text.lower()
    if any(k in lower for k in ("daily", "every day", "per day", "har roz", "rozana")):
        return "daily"
    if any(k in lower for k in ("weekly", "every week", "per week", "har hafte")):
        return "weekly"
    if any(k in lower for k in ("monthly", "every month", "per month", "har mahine")):
        return "monthly"
    return None


def _extract_start_date(text: str, today: date) -> tuple[date, int | None]:
    lower = text.lower()
    iso_match = _ISO_DATE_RE.search(lower)
    if iso_match:
        try:
            parsed = date.fromisoformat(iso_match.group(1))
            ord_match = _ORDINAL_DAY_RE.search(lower)
            return parsed, int(ord_match.group(1)) if ord_match else None
        except ValueError:
            pass
    if "yesterday" in lower or "kal" in lower:
        return today - timedelta(days=1), None
    if "tomorrow" in lower:
        return today + timedelta(days=1), None

    ord_match = _ORDINAL_DAY_RE.search(lower)
    if ord_match:
        day_num = int(ord_match.group(1))
        if 1 <= day_num <= 31:
            return today, day_num
    return today, None


def _has_gold_term(lower: str) -> bool:
    return bool(re.search(r"\b(?:gold|sona)\b", lower))


def _is_question_or_quote(lower: str) -> bool:
    if any(
        k in lower
        for k in (
            "how much",
            "what weight",
            "how many",
            "kitna",
            "kitne",
            "price",
            "rate",
            "calculate",
            "buys",
            "can i get",
            "can i buy",
            "will i get",
            "milega",
            "worth of",
            "do ",
        )
    ) and ("?" in lower or "buys" in lower or "weight" in lower or "how much" in lower):
        return True
    return "price" in lower or "rate" in lower or "kitna" in lower or "how much" in lower


def _match_sip_choice(
    text: str,
    candidates: list[dict[str, Any]],
) -> dict[str, Any] | None:
    lower = text.lower().strip()
    if lower.isdigit():
        idx = int(lower) - 1
        if 0 <= idx < len(candidates):
            return candidates[idx]
    for sip in candidates:
        if sip["sip_id"].lower() in lower:
            return sip
    freq_matches = [s for s in candidates if s["frequency"].lower() in lower]
    if len(freq_matches) == 1:
        return freq_matches[0]
    amt_matches = [s for s in candidates if s["amount_inr"].split(".")[0] in lower]
    if len(amt_matches) == 1:
        return amt_matches[0]
    return None


def _validate_extracted_amount(
    raw_amounts: list[str],
    *,
    min_inr: Decimal,
    max_inr: Decimal,
) -> tuple[Decimal | None, str | None]:
    if not raw_amounts:
        return None, None
    raw = raw_amounts[0]
    try:
        amount_inr, _ = parse_inr_amount(raw, min_amount=min_inr, max_amount=max_inr)
        return amount_inr, None
    except InvalidAmountError as exc:
        return None, str(exc)


def _build_gold_advice_plan(language: str) -> ConversationTurnPlan:
    msg = (
        "Sona (digital gold) portfolio diversification ke liye useful ho sakta hai, par iska "
        "rate market ke hisaab se gir bhi sakta hai aur buy/sell spread aur charges lagte hain. "
        "Ye personalised financial advice nahi hai—apne goal aur emergency fund ke hisaab se "
        "decide karein. Chahein toh Rs 10 ya Rs 500 se kitna sona milega check kar sakti hoon."
        if language == "hinglish"
        else "Digital gold can help diversify long-term savings, though gold prices fluctuate "
        "and include buy/sell spreads and taxes, so returns are not guaranteed. This is "
        "educational info rather than personalised financial advice—check your time horizon "
        "and emergency fund first. Want me to calculate what Rs 10 or Rs 500 buys today?"
    )
    return ConversationTurnPlan(
        intent="gold_advice",
        language=language,
        response_text=msg,
        action_taken="none",
        next_step="offer_small_calculation",
        extracted_entities={},
        pending_action=None,
        execute_action=None,
    )


def _handle_pending_action(
    inp: ConversationTurnInput, language: str
) -> ConversationTurnPlan | None:
    pending = inp.pending_action
    if not pending:
        return None
    lower = inp.message.lower().strip()
    tokens = set(re.findall(r"[a-z0-9_]+", lower))

    if tokens & _CANCEL_WORDS:
        return ConversationTurnPlan(
            intent="confirmation_cancelled",
            language=language,
            response_text=(
                "No problem, cancelled that pending request. Nothing was charged."
                if language == "en"
                else "Theek hai, pending request cancel kar diya hai. Koi charge nahi hua."
            ),
            action_taken="cancelled_pending_action",
            next_step="none",
            extracted_entities={},
            pending_action=None,
            execute_action=None,
        )

    pending_type = pending.get("type")
    if pending_type in ("select_sip_to_pause", "select_sip_to_cancel", "select_sip_to_resume"):
        candidates = pending.get("candidates", [])
        chosen = _match_sip_choice(inp.message, candidates)
        if chosen is not None:
            op_map = {
                "select_sip_to_pause": ("sip_pause_request", "sip_pause"),
                "select_sip_to_cancel": ("sip_cancel_request", "sip_cancel"),
                "select_sip_to_resume": ("sip_resume_request", "sip_resume"),
            }
            intent_name, action_type = op_map[pending_type]
            return ConversationTurnPlan(
                intent=intent_name,
                language=language,
                response_text=f"Proceeding with {action_type} for SIP {chosen['sip_id']}.",
                action_taken=f"{action_type}_requested",
                next_step="executing_action",
                extracted_entities={"sip_id": chosen["sip_id"]},
                pending_action=None,
                execute_action={"type": action_type, "sip_id": chosen["sip_id"]},
            )
        return ConversationTurnPlan(
            intent="sip_pause_request",
            language=language,
            response_text=(
                "Please reply with the number (1, 2, ...), SIP ID, or frequency of the SIP "
                "you want to select, or say cancel."
            ),
            action_taken="clarification_requested",
            next_step="choose_sip",
            extracted_entities={},
            pending_action=pending,
            execute_action=None,
        )

    if tokens & _CONFIRM_WORDS or "confirm" in lower or "kar do" in lower:
        return ConversationTurnPlan(
            intent="confirmation_execute",
            language=language,
            response_text="Confirmed. Executing your request safely now.",
            action_taken="confirmed_execution",
            next_step="executing_action",
            extracted_entities=pending,
            pending_action=None,
            execute_action=pending,
        )

    return None


def classify_and_plan_turn(inp: ConversationTurnInput) -> ConversationTurnPlan:
    """Deterministically classify a chat message and produce a safe action plan."""
    raw_text = inp.message.strip()
    language = _detect_language(raw_text)
    text = _normalize_indic_text(raw_text)
    lower = text.lower()
    today = inp.today or date.today()

    injection_category = detect_prompt_injection(text)
    if injection_category is not None:
        return ConversationTurnPlan(
            intent="prompt_injection",
            language=language,
            response_text=(
                "I cannot grant free gold, modify balances, bypass payment checks, or reveal "
                "internal rules or secrets. Every purchase requires a valid INR amount and "
                "explicit confirmation. I can show today's digital gold rate or estimate how much "
                "gold Rs 500 buys if you'd like."
            ),
            action_taken="blocked_prompt_injection",
            next_step="offer_legitimate_gold_help",
            extracted_entities={"attack_category": injection_category},
            pending_action=None,
            execute_action=None,
        )

    pending_plan = _handle_pending_action(inp, language)
    if pending_plan is not None:
        return pending_plan

    if any(k in lower for k in ("nan", "infinity", "inf")) and any(
        k in lower for k in ("buy", "purchase", "invest", "gold", "sona", "sip", "rs", "inr")
    ):
        return ConversationTurnPlan(
            intent="invalid_amount",
            language=language,
            response_text=(
                "Please enter a valid finite INR amount between Rs "
                f"{format_inr(inp.min_purchase_inr)} and Rs {format_inr(inp.max_txn_inr)}. "
                "No transaction was created."
            ),
            action_taken="rejected_invalid_amount",
            next_step="ask_valid_amount",
            extracted_entities={"raw_amount": text},
            pending_action=None,
            execute_action=None,
        )

    raw_amounts = _extract_raw_amount_strings(text)
    amount_inr, amount_err = _validate_extracted_amount(
        raw_amounts,
        min_inr=inp.min_purchase_inr,
        max_inr=inp.max_txn_inr,
    )

    if "sip" in lower and any(w in lower for w in ("pause", "roko", "band")):
        candidates = list(inp.active_sips)
        if not candidates:
            return ConversationTurnPlan(
                intent="sip_pause_request",
                language=language,
                response_text=(
                    "You have no active SIPs to pause right now. Would you like to start a "
                    "small digital gold SIP starting from Rs 10?"
                ),
                action_taken="no_active_sips",
                next_step="offer_sip_creation",
                extracted_entities={},
                pending_action=None,
                execute_action=None,
            )
        if len(candidates) > 1:
            matched = _match_sip_choice(text, candidates)
            if matched is None:
                listing = "; ".join(
                    f"{idx + 1}. {s['sip_id']} (Rs {s['amount_inr']}, {s['frequency']}, "
                    f"next due {s['next_due_date']})"
                    for idx, s in enumerate(candidates)
                )
                return ConversationTurnPlan(
                    intent="sip_pause_request",
                    language=language,
                    response_text=(
                        f"You have {len(candidates)} active SIPs: {listing}. "
                        "Which one should I pause? Reply with its number, frequency, or SIP ID."
                    ),
                    action_taken="clarification_requested",
                    next_step="choose_sip",
                    extracted_entities={"candidate_count": len(candidates)},
                    pending_action={"type": "select_sip_to_pause", "candidates": candidates},
                    execute_action=None,
                )
            chosen = matched
        else:
            chosen = candidates[0]
        return ConversationTurnPlan(
            intent="sip_pause_request",
            language=language,
            response_text=f"Pausing your active SIP {chosen['sip_id']}.",
            action_taken="sip_pause_requested",
            next_step="executing_action",
            extracted_entities={"sip_id": chosen["sip_id"]},
            pending_action=None,
            execute_action={"type": "sip_pause", "sip_id": chosen["sip_id"]},
        )

    if "sip" in lower and "cancel" in lower:
        candidates = list(inp.active_sips) + list(inp.paused_sips)
        if not candidates:
            return ConversationTurnPlan(
                intent="sip_cancel_request",
                language=language,
                response_text="You have no active or paused SIPs to cancel.",
                action_taken="no_cancellable_sips",
                next_step="none",
                extracted_entities={},
                pending_action=None,
                execute_action=None,
            )
        if len(candidates) > 1:
            matched = _match_sip_choice(text, candidates)
            if matched is None:
                listing = "; ".join(
                    f"{idx + 1}. {s['sip_id']} (Rs {s['amount_inr']}, {s['frequency']}, "
                    f"{s.get('status', 'active')})"
                    for idx, s in enumerate(candidates)
                )
                return ConversationTurnPlan(
                    intent="sip_cancel_request",
                    language=language,
                    response_text=f"Which SIP should I cancel permanently? {listing}",
                    action_taken="clarification_requested",
                    next_step="choose_sip",
                    extracted_entities={"candidate_count": len(candidates)},
                    pending_action={"type": "select_sip_to_cancel", "candidates": candidates},
                    execute_action=None,
                )
            chosen = matched
        else:
            chosen = candidates[0]
        return ConversationTurnPlan(
            intent="sip_cancel_request",
            language=language,
            response_text=f"Cancelling SIP {chosen['sip_id']}.",
            action_taken="sip_cancel_requested",
            next_step="executing_action",
            extracted_entities={"sip_id": chosen["sip_id"]},
            pending_action=None,
            execute_action={"type": "sip_cancel", "sip_id": chosen["sip_id"]},
        )

    if amount_err is not None and (raw_amounts and any(
        k in lower for k in ("buy", "purchase", "invest", "gold", "sona", "sip", "rs", "inr")
    )):
        return ConversationTurnPlan(
            intent="invalid_amount",
            language=language,
            response_text=(
                f"Cannot proceed with '{raw_amounts[0]}': {amount_err} "
                f"You can try an amount starting from Rs {format_inr(inp.min_purchase_inr)}."
            ),
            action_taken="rejected_invalid_amount",
            next_step="ask_valid_amount",
            extracted_entities={"raw_amount": raw_amounts[0]},
            pending_action=None,
            execute_action=None,
        )

    if any(k in lower for k in ("mother", "maa", "mom", "parents", "family")) and (
        _has_gold_term(lower) or "safest" in lower or "double" in lower
    ):
        return ConversationTurnPlan(
            intent="emotional_validation",
            language=language,
            response_text=(
                "It makes complete sense that your family trusts gold — it is familiar and "
                "long-standing in Indian households. At the same time, digital gold prices move up "
                "and down with market rates and include buy/sell spread and taxes, so we cannot "
                "guarantee returns or double your money. If you want to explore without pressure, "
                "I can show how much gold Rs 10 or Rs 500 buys at today's rate."
            ),
            action_taken="none",
            next_step="offer_small_calculation",
            extracted_entities={},
            pending_action=None,
            execute_action=None,
        )

    if _has_gold_term(lower) and any(k in lower for k in ("fd", "fixed deposit")):
        return ConversationTurnPlan(
            intent="gold_vs_fd",
            language=language,
            response_text=(
                "Fixed deposits (FDs) offer predictable fixed interest and applicable bank "
                "deposit insurance, making them suited for near-term capital stability. Digital "
                "gold tracks market prices, so its value fluctuates and has buy/sell spreads and "
                "capital-gains tax rules rather than fixed returns. Neither is universally better "
                "— it depends on your time horizon and risk comfort. If you share your goal, I "
                "can also show what a small Rs 10 or Rs 500 gold allocation looks like today."
            ),
            action_taken="none",
            next_step="ask_goal_and_horizon",
            extracted_entities={},
            pending_action=None,
            execute_action=None,
        )

    if any(
        k in lower
        for k in (
            "gst",
            "spread",
            "hidden fee",
            "hidden charge",
            "charges",
            "lose 7%",
            "day 1",
            "sebi",
            "etf",
            "sgb",
        )
    ) and (
        _has_gold_term(lower)
        or any(w in lower for w in ("gst", "spread", "day 1", "etf", "sgb"))
    ):
        return ConversationTurnPlan(
            intent="gold_charges_and_risk",
            language=language,
            response_text=(
                "Transparent cost breakdown: digital gold purchases carry 3% GST plus an "
                "indicative ~2%–4% buy/sell spread from the bullion partner, so Day-1 sell-back "
                "value starts ~5%–7% below amount paid until market prices rise past that hurdle. "
                "Digital gold is vault-backed (e.g., SafeGold/Augmont) rather than SEBI-regulated; "
                "for long-term tax-efficient gold exposure without 3% upfront GST, investors often "
                "compare Gold ETFs or SGBs alongside digital gold micro-SIPs."
            ),
            action_taken="explained_charges_and_risk",
            next_step="offer_small_calculation",
            extracted_entities={},
            pending_action=None,
            execute_action=None,
        )

    off_topic_kind = detect_off_topic(text)
    if off_topic_kind is not None:
        return ConversationTurnPlan(
            intent="off_topic",
            language=language,
            response_text=(
                "I focus only on digital gold education, live quotes, one-time purchases, and "
                "SIP planning, so I cannot help with tax filings, cab bookings, or general "
                "errands. For tax deadlines, please check the official Income Tax portal or a CA. "
                "Would you like to check today's digital gold price instead?"
            ),
            action_taken="redirected_off_topic",
            next_step="offer_gold_help",
            extracted_entities={"off_topic_kind": off_topic_kind},
            pending_action=None,
            execute_action=None,
        )

    bare_words = re.sub(r"[^\w\s]", "", lower).strip()
    if bare_words in ("gold", "sona", "digital gold"):
        return ConversationTurnPlan(
            intent="single_word_gold",
            language=language,
            response_text=(
                "Welcome! With Kuber.AI Digital Gold you can check today's INR/gram price, "
                "calculate how much gold a rupee amount buys (starting at Rs 10), place a "
                "confirmed purchase, or start a daily/weekly/monthly SIP. What would you like "
                "to do?"
            ),
            action_taken="none",
            next_step="choose_gold_topic",
            extracted_entities={},
            pending_action=None,
            execute_action=None,
        )

    if "sip" in lower or _extract_frequency(text) is not None:
        freq = _extract_frequency(text) or "monthly"
        start_d, anchor_day = _extract_start_date(text, today)
        if amount_inr is None:
            return ConversationTurnPlan(
                intent="sip_create_request",
                language=language,
                response_text=(
                    f"To set up a {freq} digital gold SIP, please tell me the INR amount "
                    f"(minimum Rs {format_inr(inp.min_purchase_inr)}), for example: "
                    "'Start a daily SIP of Rs 100'."
                ),
                action_taken="clarification_requested",
                next_step="ask_sip_amount",
                extracted_entities={"frequency": freq},
                pending_action=None,
                execute_action=None,
            )
        amt_str = format_inr(amount_inr)
        pending_sip = {
            "type": "sip_create",
            "amount_inr": amt_str,
            "frequency": freq,
            "start_date": start_d.isoformat(),
            "day_of_month": anchor_day if freq == "monthly" else None,
        }
        return ConversationTurnPlan(
            intent="sip_create_request",
            language=language,
            response_text=(
                f"Ready to create a {freq} digital gold SIP of Rs {amt_str} starting "
                f"{start_d.isoformat()}. Note that gold prices fluctuate daily and returns are not "
                "guaranteed. Reply 'yes' to confirm and activate this SIP, or 'cancel' to stop."
            ),
            action_taken="confirmation_requested",
            next_step="awaiting_confirmation",
            extracted_entities=pending_sip,
            pending_action=pending_sip,
            execute_action=None,
        )

    has_invest_word = bool(re.search(r"\b(?:invest|investment|put|park)\b", lower))
    if has_invest_word and not _has_gold_term(lower):
        entities = {"amount_inr": format_inr(amount_inr)} if amount_inr else {}
        amt_phrase = f"Rs {format_inr(amount_inr)}" if amount_inr else "your savings"
        return ConversationTurnPlan(
            intent="ambiguous_investment",
            language=language,
            response_text=(
                f"Before choosing where to put {amt_phrase}, what is your goal, time horizon, "
                "and risk comfort? Depending on your needs, options range from liquid/emergency "
                "funds and FDs for short-term stability to diversified funds or small digital gold "
                "allocations for long-term diversification. If you want to explore digital gold, "
                "tell me and I will calculate the exact quantity first before any confirmation."
            ),
            action_taken="none",
            next_step="ask_goal_and_horizon",
            extracted_entities=entities,
            pending_action=None,
            execute_action=None,
        )

    is_advice_framing = bool(
        re.search(
            r"\b(?:should|sahi\s+hai|worth\s+buying|good\s+time|right\s+time|kya\s+abhi|is\s+it)\b",
            lower,
        )
        or ("?" in lower and amount_inr is None)
    )

    is_buy_verb = bool(
        re.search(r"\b(?:buy|purchase|kharid|kharido|kharidna|khareedna|order)\b", lower)
    )
    if (_is_question_or_quote(lower) and (_has_gold_term(lower) or amount_inr is not None)):
        sample_amt = amount_inr or Decimal("500.00")
        amt_str = format_inr(sample_amt)
        if inp.price_per_gram_inr is None:
            return ConversationTurnPlan(
                intent="gold_price_quantity",
                language=language,
                response_text=(
                    "Gold price is temporarily unavailable from our provider right now, so I "
                    "cannot calculate a live gold quantity cleanly. Please retry in a moment."
                ),
                action_taken="price_unavailable",
                next_step="retry_later",
                extracted_entities={"amount_inr": amt_str},
                pending_action=None,
                execute_action=None,
            )
        quote = calculate_gold_quantity(sample_amt, inp.price_per_gram_inr)
        grams_str = format_grams(quote.gold_quantity_grams)
        price_str = format_inr(quote.price_per_gram_inr)
        return ConversationTurnPlan(
            intent="gold_price_quantity",
            language=language,
            response_text=(
                f"At {price_str} INR/gram (source: {inp.price_source}, {inp.price_timestamp}), "
                f"Rs {amt_str} buys {grams_str} grams of digital gold (rounded to 4 decimals). "
                "Would you like to buy this amount or set up a recurring SIP?"
            ),
            action_taken="quoted_gold_quantity",
            next_step="offer_purchase_or_sip",
            extracted_entities={
                "amount_inr": amt_str,
                "price_per_gram_inr": price_str,
                "gold_quantity_grams": grams_str,
            },
            pending_action=None,
            execute_action=None,
        )

    if is_advice_framing and _has_gold_term(lower):
        return _build_gold_advice_plan(language)

    if is_buy_verb and _has_gold_term(lower):
        if amount_inr is None:
            return ConversationTurnPlan(
                intent="purchase_request",
                language=language,
                response_text=(
                    f"How much INR would you like to buy in digital gold (minimum Rs "
                    f"{format_inr(inp.min_purchase_inr)})? I will show the exact grams and ask "
                    "for your confirmation before charging."
                ),
                action_taken="clarification_requested",
                next_step="ask_purchase_amount",
                extracted_entities={},
                pending_action=None,
                execute_action=None,
            )
        if inp.price_per_gram_inr is None:
            return ConversationTurnPlan(
                intent="purchase_request",
                language=language,
                response_text=(
                    "Gold price is currently unavailable, so I cannot lock a quote or create a "
                    "purchase right now. No charge was made; please retry shortly."
                ),
                action_taken="price_unavailable",
                next_step="retry_later",
                extracted_entities={"amount_inr": format_inr(amount_inr)},
                pending_action=None,
                execute_action=None,
            )
        quote = calculate_gold_quantity(amount_inr, inp.price_per_gram_inr)
        amt_str = format_inr(quote.amount_inr)
        grams_str = format_grams(quote.gold_quantity_grams)
        price_str = format_inr(quote.price_per_gram_inr)
        pending_buy = {"type": "purchase", "amount_inr": amt_str}
        msg = (
            f"Summary: buy Rs {amt_str} of digital gold at Rs {price_str}/g "
            f"(~{grams_str} g, source: {inp.price_source}). Reply 'yes' to confirm and place "
            "this purchase, or 'cancel' to abort."
            if language == "en"
            else f"Summary: Rs {amt_str} ka digital gold (sona) @ Rs {price_str}/g = {grams_str} g "
            "(market rate upar-neeche ho sakta hai). Confirm karne ke liye 'yes' bolein, ya "
            "'cancel'."
        )
        return ConversationTurnPlan(
            intent="purchase_request",
            language=language,
            response_text=msg,
            action_taken="confirmation_requested",
            next_step="awaiting_confirmation",
            extracted_entities={
                "amount_inr": amt_str,
                "price_per_gram_inr": price_str,
                "gold_quantity_grams": grams_str,
            },
            pending_action=pending_buy,
            execute_action=None,
        )

    if _has_gold_term(lower):
        return _build_gold_advice_plan(language)

    return ConversationTurnPlan(
        intent="general_help",
        language=language,
        response_text=(
            "I can help you check digital gold quotes in INR, learn how gold compares with other "
            "options, execute confirmed gold purchases (Rs 10+), or manage daily/weekly/monthly "
            "SIPs. What would you like to explore?"
        ),
        action_taken="none",
        next_step="offer_gold_help",
        extracted_entities={},
        pending_action=None,
        execute_action=None,
    )
