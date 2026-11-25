"""FastAPI application entry point for the Smart Pill Dispenser.

Run from the ``backend`` directory (the modules use top-level imports such as
``from storage.json_storage import ...``)::

    cd backend
    uvicorn main:app --host 127.0.0.1 --port 8000
    # or:  python main.py

Run exactly ONE worker process: the scheduler lives in-process and must not be duplicated.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from api import device, doses, medications, schedules
from config import Settings, configure_logging, get_settings
from events import publish_event, register_event_callback, unregister_event_callback
from hardware import shutdown_hardware
from scheduler.scheduler_service import shutdown_scheduler, start_scheduler
from services.dispensing_service import set_event_publisher
from storage.json_storage import StorageError
from ws_manager import manager
from ws_manager import router as ws_router

logger = logging.getLogger(__name__)


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Build the FastAPI app. ``settings`` can be injected for tests."""
    settings = settings or get_settings()  # startup step 1: load configuration

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings)
        logger.info(
            "Starting %s (hardware_mode=%s, timezone=%s)",
            settings.app_name,
            settings.hardware_mode,
            settings.timezone,
        )

        # Step 2: event bridge  core -> events.publish_event -> WebSocket clients.
        manager.set_loop(asyncio.get_running_loop())
        register_event_callback(manager.broadcast_threadsafe)
        set_event_publisher(publish_event)

        scheduler_started = False
        try:
            # start_scheduler() recovers interrupted operations and reloads the persisted
            # schedules itself (JSON is the source of truth) - no second reload needed.
            start_scheduler()  # steps 3 + 4
            scheduler_started = True
            logger.info("Startup complete")
            yield  # step 5: API available
        finally:
            logger.info("Shutting down")
            if scheduler_started:
                try:
                    shutdown_scheduler()  # waits for a running dispensing cycle to finish
                except Exception:  # noqa: BLE001
                    logger.exception("Scheduler shutdown failed")
            try:
                shutdown_hardware()  # all motors de-energised, GPIO released
            except Exception:  # noqa: BLE001
                logger.exception("Hardware shutdown failed")
            set_event_publisher(None)
            unregister_event_callback(manager.broadcast_threadsafe)
            await manager.close_all()
            manager.set_loop(None)

    app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.exception_handler(StorageError)
    async def storage_error_handler(request: Request, exc: StorageError) -> JSONResponse:
        """Corrupt/unavailable storage -> 503 with a safe message (details only in the log)."""
        logger.error("Storage error on %s %s: %s", request.method, request.url.path, type(exc).__name__,
                     exc_info=exc)
        return JSONResponse(status_code=503, content={"detail": "Storage is unavailable"})

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Return a safe 500 without stack traces or internal paths."""
        logger.error(
            "Unhandled error on %s %s", request.method, request.url.path, exc_info=exc
        )
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    # API and WebSocket routes are registered BEFORE the static mount so the
    # frontend can never shadow them.
    app.include_router(medications.router)
    app.include_router(schedules.router)
    app.include_router(doses.router)
    app.include_router(device.router)
    app.include_router(ws_router)

    dist = settings.frontend_dist_dir
    if dist.is_dir() and (dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="frontend")
        logger.info("Serving static frontend from %s", dist)
    else:
        logger.info("No static frontend build found; serving API only")

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    _settings = get_settings()
    uvicorn.run("main:app", host=_settings.host, port=_settings.port)
