"""Optional Redis sorted sets for card velocity, with a durable SQL fallback."""

import hmac
import logging
from functools import lru_cache

from redis.asyncio import Redis
from redis.exceptions import RedisError
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from app.config import get_settings
from app.scoring.history import HISTORY_WINDOWS, HISTORY_5MIN, HISTORY_1HR, HISTORY_24HR

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def history_cache() -> Redis | None:
    url = get_settings().redis_url
    if not url:
        return None
    return Redis.from_url(url, socket_connect_timeout=0.2, socket_timeout=0.2,
                          retry=Retry(NoBackoff(), 0), decode_responses=True)


def _key(card_id: str, currency: str) -> str:
    settings = get_settings()
    secret = settings.history_secret or settings.razorpay_webhook_secret
    scope = f"card:{settings.database_url}:{currency}:{card_id}"
    return "nofraud:history:" + hmac.digest(secret.encode(), scope.encode(), "sha256").hex()


async def read_counts(card_id: str, currency: str, at: int) -> tuple[int, int, int] | None:
    client = history_cache()
    if client is None:
        return None
    key = _key(card_id, currency)
    try:
        async with client.pipeline() as batch:
            for window in (HISTORY_5MIN, HISTORY_1HR, HISTORY_24HR):
                batch.zcount(key, at - HISTORY_WINDOWS[window], f"({at}")
            five_minutes, hour, day = await batch.execute()
        return (five_minutes, hour, day)
    except (RedisError, OSError):
        logger.warning("Redis window unavailable, reading SQL history")
        return None


async def publish_history(key: tuple[str, str, int], tx_id: str, now: int) -> None:
    """Publish only committed events. A missing Redis member triggers SQL fallback."""
    client = history_cache()
    if client is None:
        return
    card_id, currency, occurred_at = key
    redis_key = _key(card_id, currency)
    ttl = HISTORY_WINDOWS[HISTORY_24HR]
    try:
        async with client.pipeline() as batch:
            batch.zadd(redis_key, {tx_id: occurred_at})
            batch.zremrangebyscore(redis_key, "-inf", f"({now - ttl}")
            batch.expire(redis_key, ttl + 1)
            await batch.execute()
    except (RedisError, OSError):
        logger.warning("Unable to publish card activity to Redis, SQL history retained")
