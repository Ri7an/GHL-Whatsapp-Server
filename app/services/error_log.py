from collections import deque
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Optional

_MAX_ERRORS = 50
_errors: deque[dict[str, Any]] = deque(maxlen=_MAX_ERRORS)
_lock = Lock()


def record_error(
    source: str,
    error_message: str,
    instance_name: Optional[str] = None,
    status_code: Optional[int] = None,
) -> None:
    """
    Append an error entry to the in-memory ring buffer (no DB writes, no message content).
    """
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "instance_name": instance_name or "-",
        "status_code": status_code,
        "error_message": str(error_message)[:500],
    }
    with _lock:
        _errors.appendleft(entry)


def get_errors() -> list[dict[str, Any]]:
    """Return recent errors newest-first."""
    with _lock:
        return list(_errors)


def clear_errors() -> None:
    """Clear the in-memory error buffer."""
    with _lock:
        _errors.clear()
