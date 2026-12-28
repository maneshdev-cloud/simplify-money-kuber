from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.infrastructure.db import connect_sqlite, init_db
from app.infrastructure.price_provider import GoldPriceProvider, PriceUnavailableError


def test_fixed_demo_provider_returns_quantized_quote(tmp_path):
    conn = connect_sqlite(str(tmp_path / "price_demo.db"))
    init_db(conn)
    provider = GoldPriceProvider(
        mode="fixed_demo",
        demo_price_per_gram_inr=Decimal("7500.00"),
        cache_ttl_seconds=300,
    )
    quote = provider.get_quote(conn)
    assert quote.price_per_gram_inr == Decimal("7500.00")
    assert quote.currency == "INR"
    assert quote.unit == "gram"
    assert quote.source == "fixed_demo"
    assert quote.is_fallback is False
    conn.close()


def test_failing_provider_raises_price_unavailable(tmp_path):
    conn = connect_sqlite(str(tmp_path / "price_fail.db"))
    init_db(conn)
    provider = GoldPriceProvider(
        mode="failing",
        demo_price_per_gram_inr=Decimal("7500.00"),
        cache_ttl_seconds=300,
    )
    with pytest.raises(PriceUnavailableError):
        provider.get_quote(conn)
    conn.close()


def test_fetched_provider_uses_fresh_cache_within_ttl_and_fails_when_stale(tmp_path):
    conn = connect_sqlite(str(tmp_path / "price_cache.db"))
    init_db(conn)
    now = datetime(2026, 12, 28, 10, 0, 0, tzinfo=timezone.utc)
    conn.execute(
        """
        INSERT INTO price_snapshots (
            id, price_per_gram_inr, currency, unit, source, provider_mode, fetched_at, is_fallback
        ) VALUES (?, ?, 'INR', 'gram', 'live_spot', 'fetched', ?, 0)
        """,
        ("snap-1", "7625.50", (now - timedelta(seconds=120)).isoformat()),
    )

    def broken_fetcher() -> Decimal:
        raise TimeoutError("upstream price timeout")

    fresh_provider = GoldPriceProvider(
        mode="fetched",
        demo_price_per_gram_inr=Decimal("7500.00"),
        cache_ttl_seconds=300,
        fetcher=broken_fetcher,
        now_fn=lambda: now,
    )
    fallback_quote = fresh_provider.get_quote(conn)
    assert fallback_quote.price_per_gram_inr == Decimal("7625.50")
    assert fallback_quote.is_fallback is True
    assert fallback_quote.source == "cached_fallback"
    assert fallback_quote.snapshot_id == "snap-1"

    stale_provider = GoldPriceProvider(
        mode="fetched",
        demo_price_per_gram_inr=Decimal("7500.00"),
        cache_ttl_seconds=60,
        fetcher=broken_fetcher,
        now_fn=lambda: now,
    )
    with pytest.raises(PriceUnavailableError):
        stale_provider.get_quote(conn)
    conn.close()
