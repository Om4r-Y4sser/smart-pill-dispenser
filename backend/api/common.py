"""Small helpers shared by the API routers."""

import logging
import re
import threading
import uuid
from typing import Any

from fastapi import HTTPException

from scheduler.scheduler_service import reload_schedules
from services.timeutil import now_cairo

logger = logging.getLogger(__name__)

#: Serialises read-modify-write sequences (slot checks, cascades) across the
#: threadpool that runs the synchronous endpoints.
WRITE_LOCK = threading.RLock()

_PATH_PATTERN = re.compile(r"(?<![\w])(?:[A-Za-z]:[\\/]|/)(?:[\w.\- ]+[\\/])+[\w.\-]*")


def new_id() -> str:
    """Return a new UUID4 string."""
    return str(uuid.uuid4())


def now_iso() -> str:
    """Current time as an ISO-8601 string in Africa/Cairo."""
    return now_cairo().isoformat(timespec="seconds")


def scrub(value: Any) -> Any:
    """Defence in depth: replace file-system paths in any string of a JSON-like structure."""
    if isinstance(value, str):
        return _PATH_PATTERN.sub("<path>", value)
    if isinstance(value, dict):
        return {key: scrub(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(item) for item in value]
    return value


def resync_scheduler() -> None:
    """Best-effort: rebuild scheduler jobs from persisted JSON (the source of truth).

    Used after a partial failure so scheduler state converges to storage state.
    A failure here is logged loudly, never swallowed silently.
    """
    try:
        reload_schedules()
    except Exception:  # noqa: BLE001
        logger.exception("Scheduler resync failed; scheduler may be out of sync until restart")


def map_service_error(exc: Exception, action: str) -> HTTPException:
    """Translate an *unexpected* exception from the core into an HTTP error.

    The core reports expected problems through result dicts (``success`` False), not exceptions,
    so anything arriving here is genuinely unexpected:
      * ``ConnectionError`` / ``TimeoutError`` -> 503 device unavailable
      * anything else                          -> 500 with a safe message
    """
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, (ConnectionError, TimeoutError)):
        logger.error("%s failed: device unavailable (%s)", action, type(exc).__name__)
        return HTTPException(status_code=503, detail="Device is unavailable")
    logger.exception("%s failed unexpectedly", action)
    return HTTPException(status_code=500, detail=f"{action} failed due to an internal error")
