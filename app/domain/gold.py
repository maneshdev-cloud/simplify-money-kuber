"""Deterministic gold quantity valuation using exact Decimal ROUND_HALF_UP."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.domain.money import GRAM_QUANT, INR_QUANT, InvalidAmountError


@dataclass(frozen=True)
class GoldQuote:
    """Immutable valuation of an INR charge into 4-decimal digital gold grams."""

    amount_inr: Decimal
    amount_paise: int
    price_per_gram_inr: Decimal
    gold_quantity_grams: Decimal
    gold_quantity_ten_thousandths: int


def calculate_gold_quantity(
    amount_inr: Decimal,
    price_per_gram_inr: Decimal,
) -> GoldQuote:
    """Calculate gold grams to 4 decimal places (ROUND_HALF_UP) without binary float."""
    if not isinstance(amount_inr, Decimal) or not isinstance(price_per_gram_inr, Decimal):
        raise InvalidAmountError("Gold calculation requires exact Decimal inputs.")
    if not amount_inr.is_finite() or not price_per_gram_inr.is_finite():
        raise InvalidAmountError("Amount and gold price must be finite.")
    if amount_inr <= Decimal("0") or price_per_gram_inr <= Decimal("0"):
        raise InvalidAmountError("Amount and gold price must be strictly positive.")

    norm_amount = amount_inr.quantize(INR_QUANT, rounding=ROUND_HALF_UP)
    norm_price = price_per_gram_inr.quantize(INR_QUANT, rounding=ROUND_HALF_UP)
    paise = int((norm_amount * 100).to_integral_exact(rounding=ROUND_HALF_UP))

    grams = (norm_amount / norm_price).quantize(GRAM_QUANT, rounding=ROUND_HALF_UP)
    units_0001g = int((grams * 10000).to_integral_exact(rounding=ROUND_HALF_UP))

    return GoldQuote(
        amount_inr=norm_amount,
        amount_paise=paise,
        price_per_gram_inr=norm_price,
        gold_quantity_grams=grams,
        gold_quantity_ten_thousandths=units_0001g,
    )
