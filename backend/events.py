"""Lightweight, framework-free event publisher.

This is the ONLY module Developer 2's core layer needs in order to emit
real-time events. It imports nothing from FastAPI, ``main.py`` or the API
routers, so it cannot cause circular imports.

Usage from the core layer (services, scheduler, hardware)::

    from events import publish_event

    publish_event("dispensing_started",
                  {"schedule_id": sid, "medication_id": mid, "slot": 1})

Callback signature (what the API layer registers at startup)::

    def callback(event: str, data: dict) -> None

Guarantees:
* ``publish_event`` never raises. A failing callback is logged and skipped.
* With no registered callbacks (e.g. in core unit tests) events are ignored.
* ``publish_event`` is thread-safe and may be called from scheduler threads.
"""

import logging
import threading
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

EventCallback = Callable[[str, Dict[str, Any]], None]

#: Event names the frontend is told to expect. Not enforced, for documentation.
KNOWN_EVENTS = (
    "dispensing_started",
    "dispensing_completed",
    "dispensing_failed",
    "dose_taken",
    "device_status_changed",
    "sensor_alert",
)

_callbacks: List[EventCallback] = []
_lock = threading.Lock()


def register_event_callback(callback: EventCallback) -> None:
    """Register ``callback`` to receive every published event (idempotent)."""
    with _lock:
        if callback not in _callbacks:
            _callbacks.append(callback)


def unregister_event_callback(callback: EventCallback) -> None:
    """Remove a previously registered callback (no error if absent)."""
    with _lock:
        if callback in _callbacks:
            _callbacks.remove(callback)


def clear_event_callbacks() -> None:
    """Remove all callbacks. Mainly useful in tests."""
    with _lock:
        _callbacks.clear()


def callback_count() -> int:
    """Return the number of registered callbacks."""
    with _lock:
        return len(_callbacks)


def publish_event(event: str, data: Optional[Dict[str, Any]] = None) -> None:
    """Publish ``event`` with ``data`` to all registered callbacks.

    Never raises: a broken callback must not abort a dispensing operation.
    """
    with _lock:
        callbacks = list(_callbacks)

    if not callbacks:
        logger.debug("Event %r published with no listeners; ignored", event)
        return

    payload = data if data is not None else {}
    for callback in callbacks:
        try:
            callback(event, payload)
        except Exception:  # noqa: BLE001 - publisher must never propagate
            logger.exception("Event callback failed for event %r", event)
