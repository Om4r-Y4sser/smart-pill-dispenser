"""WebSocket connection manager and the ``/ws/device`` endpoint.

Message format sent to every client::

    {"event": "<name>", "data": {...}, "timestamp": "<ISO-8601, UTC>"}

On connect the client first receives a ``connected`` event, after which it
receives all broadcast events. Messages sent by the client are ignored, except
the text ``ping`` which is answered with ``{"event": "pong", ...}``.

``ConnectionManager.broadcast_threadsafe`` is the callback registered with
``events.register_event_callback`` by ``main.py``. It can be called from any
thread (scheduler jobs, threadpool endpoints) and never raises.
"""

import asyncio
import logging
from concurrent.futures import Future
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

SEND_TIMEOUT_SECONDS = 5.0


def build_message(event: str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Build the JSON envelope sent to clients."""
    return {
        "event": event,
        "data": data if data is not None else {},
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


class ConnectionManager:
    """Tracks active WebSocket clients and broadcasts events to them."""

    def __init__(self, send_timeout: float = SEND_TIMEOUT_SECONDS) -> None:
        self._connections: Set[WebSocket] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._send_timeout = send_timeout

    @property
    def connection_count(self) -> int:
        """Number of currently tracked clients."""
        return len(self._connections)

    def set_loop(self, loop: Optional[asyncio.AbstractEventLoop]) -> None:
        """Store the server event loop so other threads can schedule broadcasts."""
        self._loop = loop

    async def connect(self, websocket: WebSocket) -> None:
        """Accept a client, track it and send the ``connected`` welcome event."""
        await websocket.accept()
        self._connections.add(websocket)
        logger.info("WebSocket client connected (%d active)", self.connection_count)
        await self._send(websocket, build_message("connected", {"message": "WebSocket connected"}))

    def disconnect(self, websocket: WebSocket) -> None:
        """Stop tracking a client (safe to call more than once)."""
        if websocket in self._connections:
            self._connections.discard(websocket)
            logger.info("WebSocket client removed (%d active)", self.connection_count)

    async def _send(self, websocket: WebSocket, message: Dict[str, Any]) -> bool:
        """Send to one client; drop the client on any failure. Returns success."""
        try:
            await asyncio.wait_for(websocket.send_json(message), timeout=self._send_timeout)
            return True
        except Exception as exc:  # noqa: BLE001 - any failure means a dead client
            logger.info("Dropping WebSocket client after send failure: %s", type(exc).__name__)
            self.disconnect(websocket)
            return False

    async def broadcast(self, event: str, data: Optional[Dict[str, Any]] = None) -> int:
        """Send an event to all clients. Returns the number of successful deliveries."""
        targets = list(self._connections)
        if not targets:
            logger.debug("No WebSocket clients connected; event %r not delivered", event)
            return 0
        message = build_message(event, data)
        results = await asyncio.gather(*(self._send(ws, message) for ws in targets))
        return sum(1 for ok in results if ok)

    def broadcast_threadsafe(self, event: str, data: Optional[Dict[str, Any]] = None) -> None:
        """Schedule a broadcast from any thread. Never raises; no-op without clients."""
        loop = self._loop
        if loop is None or loop.is_closed():
            logger.debug("Event loop unavailable; event %r not broadcast", event)
            return
        if not self._connections:
            logger.debug("No WebSocket clients connected; event %r skipped", event)
            return
        try:
            future = asyncio.run_coroutine_threadsafe(self.broadcast(event, data), loop)
        except RuntimeError:
            logger.warning("Could not schedule broadcast of event %r", event)
            return
        future.add_done_callback(self._log_failure)

    @staticmethod
    def _log_failure(future: "Future[Any]") -> None:
        if future.cancelled():
            return
        exc = future.exception()
        if exc is not None:
            logger.error("Broadcast failed: %r", exc)

    async def close_all(self) -> None:
        """Close every client connection (used at shutdown)."""
        for websocket in list(self._connections):
            try:
                await websocket.close(code=1001)
            except Exception:  # noqa: BLE001 - client may already be gone
                logger.debug("Error closing WebSocket client", exc_info=True)
            finally:
                self.disconnect(websocket)


manager = ConnectionManager()


async def broadcast_event(event: str, data: Optional[Dict[str, Any]] = None) -> int:
    """Reusable async helper: broadcast ``event`` to all connected clients."""
    return await manager.broadcast(event, data)


router = APIRouter()


@router.websocket("/ws/device")
async def device_events(websocket: WebSocket) -> None:
    """Real-time device event stream."""
    await manager.connect(websocket)
    try:
        while True:
            text = await websocket.receive_text()
            if text.strip().lower() == "ping":
                await manager._send(websocket, build_message("pong"))
    except WebSocketDisconnect:
        logger.debug("WebSocket client disconnected")
    except Exception:  # noqa: BLE001 - never let one client break the server
        logger.warning("WebSocket connection error", exc_info=True)
    finally:
        manager.disconnect(websocket)
