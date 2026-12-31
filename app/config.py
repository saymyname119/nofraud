"""
app/config.py — Central config loader.

Loads config.yaml once at startup. All modules import `settings` and `cfg`
from here; nothing else reads config files directly.
"""
from __future__ import annotations

import hashlib
import math
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict


# ── Pydantic Settings (from .env) ────────────────────────────────────────────


class AppSettings(BaseSettings):
    """Environment-variable-backed settings (secrets, URLs)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""

    app_env: Literal["development", "test", "production"] = "development"
    dashboard_password: str = ""
    history_secret: str = ""
    log_level: str = "INFO"

    database_url: str = "sqlite+aiosqlite:///./fraudspike.db"
    redis_url: str = ""


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    return AppSettings()


# ── YAML Config ──────────────────────────────────────────────────────────────

_CONFIG_PATH = Path(__file__).parent.parent / "config.yaml"


@lru_cache(maxsize=1)
def _config_bytes() -> bytes:
    return _CONFIG_PATH.read_bytes()


@lru_cache(maxsize=1)
def load_config() -> dict[str, Any]:
    """Parse the same byte sequence used for the configuration fingerprint."""
    return yaml.safe_load(_config_bytes())


@lru_cache(maxsize=1)
def get_config_hash() -> str:
    """SHA-256 of the raw config.yaml bytes. Recorded on every decision."""
    raw = _config_bytes()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def get_amount_thresholds() -> list[dict]:
    """Return the list of amount-bucket threshold dicts from config."""
    return load_config()["thresholds"]["amount_buckets"]


def get_verify_threshold_ratio() -> float:
    """Return the ratio used to derive VERIFY from the amount bucket's HOLD threshold."""
    ratio = float(load_config()["thresholds"].get("verify_threshold_ratio", 0.6))
    if not 0 <= ratio <= 1:
        raise ValueError("thresholds.verify_threshold_ratio must be between 0 and 1")
    return ratio


def get_cost_params() -> dict[str, float]:
    return load_config()["cost_params"]


def get_circuit_breaker_cfg() -> dict:
    return load_config()["circuit_breaker"]


def get_idempotency_cfg() -> dict:
    return load_config()["idempotency"]


def is_shadow_mode() -> bool:
    return load_config()["shadow_mode"]


def get_model_cfg() -> dict:
    return load_config()["model"]


def get_velocity_review_limit() -> int | None:
    policy = load_config().get("velocity_review", {})
    value = policy.get("prior_payments_5min")
    if value is not None and (type(value) is not int or value < 1):
        raise ValueError("velocity_review.prior_payments_5min must be a positive integer")
    enabled = policy.get("enable_gateway", False)
    if type(enabled) is not bool:
        raise ValueError("velocity_review.enable_gateway must be a YAML boolean")
    if not is_razorpay_mock() and not enabled:
        return None
    return value


def get_audit_cfg() -> dict:
    return load_config()["audit"]


def get_compliance_lists() -> dict:
    return load_config().get("compliance", {})


def is_razorpay_mock() -> bool:
    return load_config()["razorpay"]["mock_mode"]


def validate_runtime() -> None:
    """Reject unsafe combinations before accepting any payment."""
    settings = get_settings()
    for flag in (is_razorpay_mock(), is_shadow_mode()):
        if type(flag) is not bool:
            raise ValueError("mock_mode and shadow_mode must be YAML booleans")
    get_verify_threshold_ratio()
    get_velocity_review_limit()
    maximum, cutoff = 0, 1.0
    for band in get_amount_thresholds():
        limit, threshold = band["max_amount"], band["min_fraud_prob"]
        if not (limit > maximum and 0 < threshold <= cutoff):
            raise ValueError("Amount bands must increase and HOLD probabilities must stay level or decrease")
        maximum, cutoff = limit, threshold
    if maximum != math.inf:
        raise ValueError("Amount bands must cover all positive amounts")
    breaker = get_circuit_breaker_cfg()
    for field in ("hold_rate_window_seconds", "minimum_sample", "hysteresis_seconds"):
        if type(breaker[field]) is not int or breaker[field] < 1:
            raise ValueError(f"Invalid circuit breaker setting: {field}")
    cap = breaker.get("max_decisions_per_minute")
    if cap is not None and (type(cap) is not int or cap < 1):
        raise ValueError("Invalid max_decisions_per_minute")
    if not 0 < breaker["hold_rate_threshold"] <= 1:
        raise ValueError("Invalid hold rate threshold")
    for name, values in get_compliance_lists().items():
        if not isinstance(values, list) or any(not isinstance(i, str) or not i.strip() for i in values):
            raise ValueError(f"Invalid policy list: {name}")
    if not settings.database_url.startswith(("sqlite+aiosqlite:///", "postgresql+asyncpg://")):
        raise ValueError("DATABASE_URL must use sqlite+aiosqlite or postgresql+asyncpg")
    if settings.redis_url and not settings.redis_url.startswith(("redis://", "rediss://")):
        raise ValueError("REDIS_URL must use redis or rediss")
    if settings.redis_url:
        from app.redis_history import history_cache
        history_cache()  # Parse the URL before processing the first payment.
    if settings.app_env == "production" or not is_razorpay_mock():
        for key in ("dashboard_password", "razorpay_webhook_secret", "history_secret"):
            value = getattr(settings, key).strip()
            if len(value) < 16 or "REPLACE_ME" in value.upper():
                raise ValueError(f"Set a private {key.upper()} of at least 16 characters")
        if len({settings.dashboard_password, settings.history_secret, settings.razorpay_webhook_secret}) != 3:
            raise ValueError("Dashboard, history and webhook credentials must be distinct")
    if not is_razorpay_mock():
        if get_compliance_lists().get("allowlisted_emails"):
            raise ValueError("Email allowlisting is only available in mock mode")
        if not settings.razorpay_key_id.startswith(("rzp_test_", "rzp_live_")) or any(
            not value.strip() or "MOCK" in value.upper() or "REPLACE_ME" in value.upper()
            for value in (settings.razorpay_key_id, settings.razorpay_key_secret)
        ):
            raise ValueError("Set valid Razorpay credentials before enabling gateway calls")
