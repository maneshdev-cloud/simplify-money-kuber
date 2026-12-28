"""Runtime settings parsed safely from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Settings:
    """Application runtime configuration."""

    app_version: str = "0.1.0"
    database_path: str = "./data/kuber.db"
    log_level: str = "INFO"
    price_provider_mode: str = "fixed_demo"
    demo_gold_price_per_gram_inr: Decimal = Decimal("7500.00")
    price_cache_ttl_seconds: int = 300
    min_purchase_inr: Decimal = Decimal("10.00")
    max_txn_inr: Decimal = Decimal("1000000.00")
    past_start_max_days: int = 365
    max_catchup_instalments_per_run: int = 31


def get_settings() -> Settings:
    """Load current runtime settings from environment variables."""
    return Settings(
        app_version=os.getenv("APP_VERSION", "0.1.0"),
        database_path=os.getenv("DATABASE_PATH", "./data/kuber.db"),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        price_provider_mode=os.getenv("PRICE_PROVIDER_MODE", "fixed_demo"),
        demo_gold_price_per_gram_inr=Decimal(
            os.getenv("DEMO_GOLD_PRICE_PER_GRAM_INR", "7500.00")
        ),
        price_cache_ttl_seconds=int(os.getenv("PRICE_CACHE_TTL_SECONDS", "300")),
        min_purchase_inr=Decimal(os.getenv("MIN_PURCHASE_INR", "10.00")),
        max_txn_inr=Decimal(os.getenv("MAX_TXN_INR", "1000000.00")),
        past_start_max_days=int(os.getenv("PAST_START_MAX_DAYS", "365")),
        max_catchup_instalments_per_run=int(
            os.getenv("MAX_CATCHUP_INSTALMENTS_PER_RUN", "31")
        ),
    )
