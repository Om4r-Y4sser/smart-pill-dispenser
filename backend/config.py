"""Centralised configuration for the Smart Pill Dispenser backend.

Two namespaces (decision D-2):

* ``SPD_*``  - hardware and storage, read by the CORE layer (this module only reads/validates
  ``SPD_HARDWARE_MODE``; the other values are owned by the hardware/storage modules):

  ===================== ============================================================
  SPD_HARDWARE_MODE      ``mock`` (default) or ``real``. Real needs the next variable.
  SPD_HARDWARE_CONFIG    path to the real-hardware JSON (GPIO pins, calibration, ...)
  SPD_DATA_FILE          data.json location (default ``backend/storage/data.json``)
  SPD_SLOT_STATE_FILE    per-slot readiness file (default ``slot_state.json`` next to data)
  SPD_MAX_LATE_SECONDS   overdue limit for scheduled doses (default 300)
  SPD_MAX_EARLY_SECONDS  early limit (default 300)
  ===================== ============================================================

* ``PILL_*`` - API only: ``PILL_HOST`` (127.0.0.1), ``PILL_PORT`` (8000), ``PILL_CORS_ORIGINS``
  (Next.js dev server), ``PILL_LOG_LEVEL`` (INFO), ``PILL_FRONTEND_DIST`` (``<project>/frontend/out``).

The timezone is fixed to ``Africa/Cairo`` (decision D-6) and defined once, in
``services.timeutil``. GPIO pins and motor calibration values are never defined in code.
"""

import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Tuple

from hardware import ENV_HARDWARE_MODE, HardwareConfigError, get_hardware_mode
from services.timeutil import TIMEZONE_NAME

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent

ENV_PREFIX = "PILL_"
VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
DEFAULT_CORS_ORIGINS: Tuple[str, ...] = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)
LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


class ConfigError(ValueError):
    """Raised when an environment variable holds an invalid value."""


def _get_env(name: str, default: str) -> str:
    """Return the stripped value of ``PILL_<name>`` or ``default`` if unset/blank."""
    value = os.environ.get(ENV_PREFIX + name)
    if value is None or not value.strip():
        return default
    return value.strip()


def _get_port(default: int) -> int:
    raw = _get_env("PORT", str(default))
    try:
        port = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{ENV_PREFIX}PORT must be an integer, got {raw!r}") from exc
    if not 1 <= port <= 65535:
        raise ConfigError(f"{ENV_PREFIX}PORT must be between 1 and 65535, got {port}")
    return port


@dataclass(frozen=True)
class Settings:
    """Immutable application settings."""

    app_name: str = "Smart Pill Dispenser"
    app_version: str = "0.2.0"
    host: str = "127.0.0.1"
    port: int = 8000
    cors_origins: Tuple[str, ...] = DEFAULT_CORS_ORIGINS
    hardware_mode: str = "mock"
    log_level: str = "INFO"
    frontend_dist_dir: Path = PROJECT_ROOT / "frontend" / "out"

    @property
    def timezone(self) -> str:
        """Always ``Africa/Cairo`` (single definition in ``services.timeutil``)."""
        return TIMEZONE_NAME

    @property
    def use_real_hardware(self) -> bool:
        """True only when real hardware was explicitly requested via SPD_HARDWARE_MODE=real."""
        return self.hardware_mode == "real"

    @classmethod
    def from_env(cls) -> "Settings":
        """Build settings from environment variables, validating every value."""
        try:
            hardware_mode = get_hardware_mode()  # the core's own parser: one source of truth
        except HardwareConfigError as exc:
            raise ConfigError(str(exc)) from exc

        log_level = _get_env("LOG_LEVEL", "INFO").upper()
        if log_level not in VALID_LOG_LEVELS:
            raise ConfigError(
                f"{ENV_PREFIX}LOG_LEVEL must be one of {VALID_LOG_LEVELS}, got {log_level!r}"
            )

        raw_origins = _get_env("CORS_ORIGINS", ",".join(DEFAULT_CORS_ORIGINS))
        origins = tuple(o.strip() for o in raw_origins.split(",") if o.strip())

        return cls(
            host=_get_env("HOST", cls.host),
            port=_get_port(cls.port),
            cors_origins=origins or DEFAULT_CORS_ORIGINS,
            hardware_mode=hardware_mode,
            log_level=log_level,
            frontend_dist_dir=Path(
                _get_env("FRONTEND_DIST", str(cls.frontend_dist_dir))
            ).expanduser(),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (read from the environment once)."""
    return Settings.from_env()


def configure_logging(settings: Settings) -> None:
    """Configure root logging once; safe to call repeatedly."""
    level = getattr(logging, settings.log_level)
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=level, format=LOG_FORMAT)
    root.setLevel(level)
