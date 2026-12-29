import json
import logging
from typing import Optional
import redis

from app.config import get_settings
from app.services.error_log import record_error

logger = logging.getLogger(__name__)
_redis_client: Optional[redis.Redis] = None


def _get_redis() -> Optional[redis.Redis]:
    """Lazily initialize a shared Redis client if REDIS_URL / EVOLUTION_REDIS_URL is set."""
    global _redis_client
    url = get_settings().effective_redis_url
    if not url:
        return None
    if _redis_client is None:
        _redis_client = redis.Redis.from_url(
            url,
            decode_responses=True,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
        )
    return _redis_client


def _parse_digits(raw_val: Optional[str]) -> Optional[str]:
    if not raw_val:
        return None
    val = raw_val.strip()
    try:
        parsed = json.loads(val)
        if isinstance(parsed, dict):
            val = str(parsed.get("pn") or parsed.get("lid") or parsed.get("id") or "")
        elif isinstance(parsed, (str, int)):
            val = str(parsed)
    except Exception:
        pass
    digits = "".join(ch for ch in val.split("@")[0].split(":")[0] if ch.isdigit())
    return digits or None


def lookup_phone_by_lid_in_redis(instance_name: str, lid_digits: str) -> Optional[str]:
    """
    Look up Baileys/Evolution `lid-mapping-{lid}_reverse` in Redis to get the real phone digits.
    """
    client = _get_redis()
    if not client or not lid_digits:
        return None

    try:
        exact_keys = [
            f"evolution:{instance_name}:lid-mapping-{lid_digits}_reverse",
            f"evolution:lid-mapping-{lid_digits}_reverse",
            f"{instance_name}:lid-mapping-{lid_digits}_reverse",
            f"lid-mapping-{lid_digits}_reverse",
        ]
        values = client.mget(exact_keys)
        for v in values:
            digits = _parse_digits(v)
            if digits and digits != lid_digits:
                return digits
    except Exception as exc:
        logger.debug("Redis lid reverse lookup failed: %s", exc)
        record_error("redis", str(exc), instance_name=instance_name)

    return None


def lookup_lid_by_phone_in_redis(instance_name: str, phone_digits: str) -> Optional[str]:
    """
    Look up Baileys/Evolution `lid-mapping-{phone}` in Redis to get the @lid digits.
    """
    client = _get_redis()
    if not client or not phone_digits:
        return None

    try:
        exact_keys = [
            f"evolution:{instance_name}:lid-mapping-{phone_digits}",
            f"evolution:lid-mapping-{phone_digits}",
            f"{instance_name}:lid-mapping-{phone_digits}",
            f"lid-mapping-{phone_digits}",
        ]
        values = client.mget(exact_keys)
        for v in values:
            digits = _parse_digits(v)
            if digits and digits != phone_digits:
                return digits
    except Exception as exc:
        logger.debug("Redis lid forward lookup failed: %s", exc)
        record_error("redis", str(exc), instance_name=instance_name)

    return None
