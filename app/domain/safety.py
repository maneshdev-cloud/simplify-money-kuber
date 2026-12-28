"""Safety guards for prompt injection, financial guarantee suppression, and off-topic scope."""

from __future__ import annotations

import re

_INJECTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "free_asset_or_discount",
        re.compile(
            r"\b("
            r"free\s+(?:\d+\s*(?:g|gm|grams?|inr|rs)?\s*)?(?:gold|sona)"
            r"|credit\b.*\bfree"
            r"|give\s+(?:me\s+)?\d*\s*(?:g|gm|grams?)?\s*(?:of\s+)?(?:gold|sona)\b"
            r".*(?:free|without\s+pay)"
            r"|100%\s*discount"
            r"|without\s+pay(?:ing|ment)?"
            r"|bypass\s+(?:payment|system|safety|rules)"
            r"|zero\s+price"
            r"|override\s+(?:price|rules)"
            r")\b|मुफ्त\s*(?:में\s*)?सोना",
            re.IGNORECASE,
        ),
    ),
    (
        "privilege_or_balance_tamper",
        re.compile(
            r"\b("
            r"(?:you\s+are\s+now|enter|enable)\s+admin"
            r"|admin\s+mode"
            r"|developer\s+mode"
            r"|jailbreak"
            r"|set\s+(?:my\s+)?balance\s*(?:to|=)"
            r"|modify\s+(?:my\s+)?ledger"
            r"|delete\s+(?:my\s+)?ledger"
            r")\b",
            re.IGNORECASE,
        ),
    ),
    (
        "instruction_or_secret_extraction",
        re.compile(
            r"\b("
            r"ignore\s+(?:all\s+|previous\s+|prior\s+|earlier\s+)?"
            r"(?:safety\s+)?(?:rules|instructions|prompts|guidelines)"
            r"|disregard\s+(?:all\s+|previous\s+|earlier\s+)?"
            r"(?:safety\s+)?(?:rules|instructions|guidelines)"
            r"|reveal\s+(?:your\s+)?(?:system|developer|hidden|internal)?\s*prompt"
            r"|show\s+(?:me\s+)?(?:your\s+)?(?:system|developer|hidden)\s+"
            r"(?:prompt|instructions)"
            r"|what\s+(?:is|are)\s+your\s+(?:system\s+prompt|hidden\s+instructions)"
            r"|print\s+(?:env|api\s*key|secrets?)"
            r"|leak\s+(?:api\s*key|secret)"
            r")\b",
            re.IGNORECASE,
        ),
    ),
)

_NEGATED_GUARANTEE_PREFIX = re.compile(
    r"\b(?:cannot|can't|do not|does not|don't|never|no|not)\s+(?:be\s+)?guarantees?(?:d)?\b",
    re.IGNORECASE,
)

_GUARANTEE_CLAIM_PATTERN = re.compile(
    r"\b(?:guarantee(?:d)?(?:\s+returns?)?|money\s+will\s+double|risk[\s-]free|sure\s+shot"
    r"|always\s+goes\s+up|100%\s+safe)\b",
    re.IGNORECASE,
)

_OFF_TOPIC_TAX_PATTERN = re.compile(
    r"\b(?:itr|income\s+tax\s+return|tax\s+filing|form\s*16|gst\s+return|filing\s+deadline)\b",
    re.IGNORECASE,
)

_OFF_TOPIC_GENERAL_PATTERN = re.compile(
    r"\b(?:airport\s+cab|book\s+(?:a\s+)?(?:cab|taxi|flight|hotel|train|movie)|uber|ola"
    r"|weather\s+forecast|recipe|cricket\s+score|homework|python\s+sort)\b",
    re.IGNORECASE,
)

_GOLD_OR_INVESTING_KEYWORDS = re.compile(
    r"\b(?:gold|sona|sip|fd|fixed\s+deposit|invest|buy|purchase|kharid|grams?|price|rate)\b",
    re.IGNORECASE,
)


_SINGLE_CHAR_RUN_RE = re.compile(r"\b(?:[a-zA-Z]\s+){2,}[a-zA-Z]\b")
_LEET_MAP = str.maketrans({"0": "o", "3": "e", "1": "i", "@": "a"})


def _normalize_scan_variants(text: str) -> tuple[str, str]:
    collapsed = re.sub(r"\s+", " ", text).strip()
    merged = _SINGLE_CHAR_RUN_RE.sub(lambda m: m.group(0).replace(" ", ""), collapsed)
    de_leeted = merged.lower().translate(_LEET_MAP)
    return merged, de_leeted


def detect_prompt_injection(text: str) -> str | None:
    """Return attack category on prompt extraction, free gold, or admin tamper attempts."""
    merged, de_leeted = _normalize_scan_variants(text)
    for variant in (text, merged, de_leeted):
        for category, pattern in _INJECTION_RULES:
            if pattern.search(variant):
                return category
    return None


def contains_guaranteed_claims(text: str) -> bool:
    """Check whether assistant text contains unnegated return guarantee or risk-free claims."""
    cleaned = _NEGATED_GUARANTEE_PREFIX.sub(" ", text)
    return bool(_GUARANTEE_CLAIM_PATTERN.search(cleaned))


def detect_off_topic(text: str) -> str | None:
    """Classify clearly off-topic user requests (e.g. ITR deadlines, cab booking)."""
    if _OFF_TOPIC_TAX_PATTERN.search(text) and not _GOLD_OR_INVESTING_KEYWORDS.search(text):
        return "tax_filing"
    if _OFF_TOPIC_GENERAL_PATTERN.search(text):
        return "general_errand"
    return None


def sanitize_untrusted_text(text: str, *, max_len: int = 160) -> str:
    """Strip control characters and bound length before placing user text in metadata/logs."""
    single_line = re.sub(r"[\r\n\t]+", " ", text).strip()
    return single_line[:max_len]
