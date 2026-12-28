"""Deterministic Decimal and integer-paise money arithmetic."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

INR_QUANT = Decimal("0.01")
GRAM_QUANT = Decimal("0.0001")
DEFAULT_MIN_PURCHASE_INR = Decimal("10.00")
DEFAULT_MAX_TXN_INR = Decimal("1000000.00")
_PLAIN_DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")


class InvalidAmountError(ValueError):
    """Base error for invalid money or quantity inputs."""


class InvalidAmountPrecisionError(InvalidAmountError):
    """Raised when an INR amount specifies more than 2 decimal places."""


class BelowMinimumAmountError(InvalidAmountError):
    """Raised when an INR amount is below the configured policy minimum."""

    def __init__(self, minimum_inr: Decimal) -> None:
        self.minimum_inr = minimum_inr
        super().__init__(f"Minimum digital gold amount is Rs {format_inr(minimum_inr)}.")


class AboveMaximumAmountError(InvalidAmountError):
    """Raised when an INR amount exceeds the documented transaction cap."""

    def __init__(self, maximum_inr: Decimal) -> None:
        self.maximum_inr = maximum_inr
        super().__init__(
            f"Amount exceeds the single-transaction limit of Rs {format_inr(maximum_inr)}."
        )


def parse_inr_amount(
    raw: str | int | Decimal,
    *,
    min_amount: Decimal = DEFAULT_MIN_PURCHASE_INR,
    max_amount: Decimal = DEFAULT_MAX_TXN_INR,
) -> tuple[Decimal, int]:
    """Parse a positive INR amount strictly as Decimal (2 dp) and integer paise."""
    if isinstance(raw, (bool, float)):
        raise InvalidAmountError(
            "Amount must be provided as an exact decimal string, not float/bool."
        )

    if isinstance(raw, Decimal):
        dec = raw
    elif isinstance(raw, int):
        dec = Decimal(raw)
    elif isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            raise InvalidAmountError("Amount cannot be empty.")
        if not _PLAIN_DECIMAL_RE.match(cleaned):
            raise InvalidAmountError(
                f"Amount must use plain decimal digits (no scientific notation or text): {raw!r}"
            )
        try:
            dec = Decimal(cleaned)
        except InvalidOperation as exc:
            raise InvalidAmountError(f"Invalid numeric amount: {raw!r}") from exc
    else:
        raise InvalidAmountError(f"Unsupported amount type: {type(raw).__name__}")

    if not dec.is_finite():
        raise InvalidAmountError("Amount must be a finite number.")

    if dec <= Decimal("0"):
        raise InvalidAmountError("Amount must be greater than zero.")

    # Reject excess precision (e.g. Rs 333.333) rather than silently rounding user input
    exp = dec.as_tuple().exponent
    if isinstance(exp, int) and exp < -2:
        raise InvalidAmountPrecisionError(
            "Amount must not have more than 2 decimal places."
        )

    quantized = dec.quantize(INR_QUANT, rounding=ROUND_HALF_UP)

    if quantized < min_amount:
        raise BelowMinimumAmountError(min_amount)
    if quantized > max_amount:
        raise AboveMaximumAmountError(max_amount)

    paise = int((quantized * 100).to_integral_exact(rounding=ROUND_HALF_UP))
    return quantized, paise


def paise_to_inr(paise: int) -> Decimal:
    """Convert integer paise cleanly back to quantized 2-decimal INR Decimal."""
    return (Decimal(paise) / Decimal(100)).quantize(INR_QUANT, rounding=ROUND_HALF_UP)


def format_inr(amount: Decimal) -> str:
    """Format INR Decimal consistently with 2 decimal places."""
    return f"{amount.quantize(INR_QUANT, rounding=ROUND_HALF_UP):.2f}"


def format_grams(grams: Decimal) -> str:
    """Format gold quantity Decimal consistently with 4 decimal places."""
    return f"{grams.quantize(GRAM_QUANT, rounding=ROUND_HALF_UP):.4f}"
