"""Gold price provider abstraction supporting offline demo, live cache fallback, and fail mode."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from uuid import uuid4

import httpx

from app.domain.money import INR_QUANT

TROY_OUNCE_TO_GRAMS = Decimal("31.1034768")
LIVE_GOLD_FEED_URL = "https://data-asg.goldprice.org/dbXRates/INR"


class PriceUnavailableError(RuntimeError):
    """Raised when no valid or fresh gold price is available (fail closed)."""


@dataclass(frozen=True)
class PriceQuote:
    snapshot_id: str
    price_per_gram_inr: Decimal
    currency: str
    unit: str
    source: str
    provider_mode: str
    fetched_at: str
    is_fallback: bool


def _default_now() -> datetime:
    return datetime.now(timezone.utc)


def _fetch_live_gold_price_inr() -> Decimal:
    """Fetch spot XAU/INR per troy ounce from public feed and convert to INR per gram."""
    with httpx.Client(timeout=3.0) as client:
        response = client.get(LIVE_GOLD_FEED_URL)
        response.raise_for_status()
        payload = response.json()

    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise PriceUnavailableError("Upstream gold price feed returned no items.")
    raw_oz_price = items[0].get("xauPrice")
    if raw_oz_price is None or isinstance(raw_oz_price, bool):
        raise PriceUnavailableError("Upstream gold price feed missing xauPrice.")

    try:
        oz_price = Decimal(str(raw_oz_price))
    except InvalidOperation as exc:
        raise PriceUnavailableError("Upstream gold price feed returned invalid number.") from exc

    if not oz_price.is_finite() or oz_price <= Decimal("0"):
        raise PriceUnavailableError("Upstream gold price feed returned non-positive rate.")

    per_gram = (oz_price / TROY_OUNCE_TO_GRAMS).quantize(INR_QUANT, rounding=ROUND_HALF_UP)
    if per_gram <= Decimal("0.00"):
        raise PriceUnavailableError("Converted per-gram gold rate is non-positive.")
    return per_gram


class GoldPriceProvider:
    """Deterministic and fail-closed gold price resolution adapter."""

    def __init__(
        self,
        *,
        mode: str,
        demo_price_per_gram_inr: Decimal,
        cache_ttl_seconds: int = 300,
        fetcher: Callable[[], Decimal] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.mode = mode
        self.demo_price_per_gram_inr = demo_price_per_gram_inr.quantize(
            INR_QUANT, rounding=ROUND_HALF_UP
        )
        self.cache_ttl_seconds = cache_ttl_seconds
        self._fetcher = fetcher or _fetch_live_gold_price_inr
        self._now_fn = now_fn or _default_now

    def get_quote(self, conn: sqlite3.Connection) -> PriceQuote:
        """Resolve an explicit gold price quote or raise PriceUnavailableError."""
        now = self._now_fn()
        now_iso = now.astimezone(timezone.utc).isoformat()

        if self.mode == "failing":
            raise PriceUnavailableError("Gold price provider is explicitly configured to fail.")

        if self.mode == "fixed_demo":
            if self.demo_price_per_gram_inr <= Decimal("0"):
                raise PriceUnavailableError("Demo gold price must be strictly positive.")
            return PriceQuote(
                snapshot_id=f"ps_{uuid4().hex}",
                price_per_gram_inr=self.demo_price_per_gram_inr,
                currency="INR",
                unit="gram",
                source="fixed_demo",
                provider_mode="fixed_demo",
                fetched_at=now_iso,
                is_fallback=False,
            )

        if self.mode == "fetched":
            try:
                live_price = self._fetcher()
                if not isinstance(live_price, Decimal):
                    live_price = Decimal(str(live_price))
                quantized = live_price.quantize(INR_QUANT, rounding=ROUND_HALF_UP)
                if not quantized.is_finite() or quantized <= Decimal("0"):
                    raise PriceUnavailableError("Fetched price must be finite and positive.")
                return PriceQuote(
                    snapshot_id=f"ps_{uuid4().hex}",
                    price_per_gram_inr=quantized,
                    currency="INR",
                    unit="gram",
                    source="live_spot",
                    provider_mode="fetched",
                    fetched_at=now_iso,
                    is_fallback=False,
                )
            except Exception as exc:
                cached = self._lookup_fresh_cache(conn, now)
                if cached is not None:
                    return cached
                raise PriceUnavailableError(
                    "Live gold price unavailable and no cached price within TTL."
                ) from exc

        raise PriceUnavailableError(f"Unsupported price provider mode: {self.mode}")

    def _lookup_fresh_cache(self, conn: sqlite3.Connection, now: datetime) -> PriceQuote | None:
        row = conn.execute(
            """
            SELECT id, price_per_gram_inr, currency, unit, provider_mode, fetched_at
            FROM price_snapshots
            WHERE provider_mode = 'fetched'
            ORDER BY fetched_at DESC
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None

        try:
            fetched_at = datetime.fromisoformat(row["fetched_at"])
            if fetched_at.tzinfo is None:
                fetched_at = fetched_at.replace(tzinfo=timezone.utc)
            age_seconds = (now.astimezone(timezone.utc) - fetched_at).total_seconds()
            cached_price = Decimal(row["price_per_gram_inr"]).quantize(
                INR_QUANT, rounding=ROUND_HALF_UP
            )
        except Exception:
            return None

        if age_seconds < 0 or age_seconds > self.cache_ttl_seconds or cached_price <= Decimal("0"):
            return None

        return PriceQuote(
            snapshot_id=row["id"],
            price_per_gram_inr=cached_price,
            currency=row["currency"],
            unit=row["unit"],
            source="cached_fallback",
            provider_mode="fetched",
            fetched_at=row["fetched_at"],
            is_fallback=True,
        )


def persist_price_snapshot(conn: sqlite3.Connection, quote: PriceQuote) -> None:
    """Persist a price snapshot inside an active transaction when newly fetched."""
    conn.execute(
        """
        INSERT OR IGNORE INTO price_snapshots (
            id, price_per_gram_inr, currency, unit, source,
            provider_mode, fetched_at, is_fallback
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            quote.snapshot_id,
            f"{quote.price_per_gram_inr:.2f}",
            quote.currency,
            quote.unit,
            quote.source,
            quote.provider_mode,
            quote.fetched_at,
            1 if quote.is_fallback else 0,
        ),
    )
