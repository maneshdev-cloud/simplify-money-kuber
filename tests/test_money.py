from decimal import ROUND_HALF_EVEN, Decimal

import pytest

from app.domain.gold import GoldQuote, calculate_gold_quantity
from app.domain.money import (
    AboveMaximumAmountError,
    BelowMinimumAmountError,
    InvalidAmountError,
    InvalidAmountPrecisionError,
    format_inr,
    paise_to_inr,
    parse_inr_amount,
)


def test_parse_valid_inr_amounts_exact_paise():
    assert parse_inr_amount("500") == (Decimal("500.00"), 50000)
    assert parse_inr_amount("500.00") == (Decimal("500.00"), 50000)
    assert parse_inr_amount("333.33") == (Decimal("333.33"), 33333)
    assert paise_to_inr(50000) == Decimal("500.00")
    assert format_inr(Decimal("500")) == "500.00"


def test_parse_inr_handles_minimum_policy_deliberately():
    with pytest.raises(BelowMinimumAmountError):
        parse_inr_amount("0.50")

    amt, paise = parse_inr_amount("0.50", min_amount=Decimal("0.01"))
    assert amt == Decimal("0.50")
    assert paise == 50


def test_rejects_more_than_two_decimal_places():
    with pytest.raises(InvalidAmountPrecisionError):
        parse_inr_amount("333.333")


@pytest.mark.parametrize(
    "bad_value",
    [
        "0",
        "0.00",
        "-5000",
        "-0.01",
        "abc",
        "",
        "   ",
        "NaN",
        "Infinity",
        "-Infinity",
        "nan",
        "inf",
    ],
)
def test_rejects_zero_negative_non_numeric_and_special_floats(bad_value: str):
    with pytest.raises(InvalidAmountError):
        parse_inr_amount(bad_value)


def test_rejects_float_input_type():
    with pytest.raises(InvalidAmountError):
        parse_inr_amount(500.0)  # type: ignore[arg-type]


def test_rejects_above_documented_maximum_limit():
    with pytest.raises(AboveMaximumAmountError):
        parse_inr_amount("100000000000")


def test_calculate_gold_quantity_exact_round_half_up_500_at_7500():
    quote = calculate_gold_quantity(Decimal("500.00"), Decimal("7500.00"))
    assert isinstance(quote, GoldQuote)
    assert quote.amount_inr == Decimal("500.00")
    assert quote.amount_paise == 50000
    assert quote.price_per_gram_inr == Decimal("7500.00")
    assert quote.gold_quantity_grams == Decimal("0.0667")
    assert quote.gold_quantity_ten_thousandths == 667


def test_calculate_gold_quantity_333_33_at_7500_and_deterministic_repeat():
    q1 = calculate_gold_quantity(Decimal("333.33"), Decimal("7500.00"))
    q2 = calculate_gold_quantity(Decimal("333.33"), Decimal("7500.00"))
    assert q1 == q2
    assert q1.gold_quantity_grams == Decimal("0.0444")


def test_rounding_mode_must_be_round_half_up_not_half_even():
    """10.60 / 4000.00 == 0.00265 exact; HALF_UP -> 0.0027, HALF_EVEN -> 0.0026."""
    amount = Decimal("10.60")
    price = Decimal("4000.00")
    quote = calculate_gold_quantity(amount, price)
    wrong_half_even = (amount / price).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
    assert quote.gold_quantity_grams == Decimal("0.0027")
    assert quote.gold_quantity_grams != wrong_half_even


def test_decimal_avoids_binary_float_arithmetic_error():
    """Float math loses paise on IEEE-754 values like 19.99 * 100; Decimal stays exact."""
    float_paise_bug = int(19.99 * 100)
    assert float_paise_bug == 1998  # proves raw float trap exists

    amt, paise = parse_inr_amount("19.99")
    assert amt == Decimal("19.99")
    assert paise == 1999

    # Verify gold quantity preserves exact Decimal precision on 0.1 + 0.2 style splits
    q_sum = (
        calculate_gold_quantity(Decimal("10.00"), Decimal("7500.00")).gold_quantity_grams
        + calculate_gold_quantity(Decimal("20.00"), Decimal("7500.00")).gold_quantity_grams
    )
    assert q_sum == Decimal("0.0040")


def test_rejects_non_positive_gold_price():
    with pytest.raises(InvalidAmountError):
        calculate_gold_quantity(Decimal("100.00"), Decimal("0.00"))
    with pytest.raises(InvalidAmountError):
        calculate_gold_quantity(Decimal("100.00"), Decimal("-7500.00"))
