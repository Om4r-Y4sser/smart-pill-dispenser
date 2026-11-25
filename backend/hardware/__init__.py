"""Hardware selection (centralized).

Mode comes from ``SPD_HARDWARE_MODE``: ``mock`` (DEFAULT) or ``real``.
Real mode additionally needs ``SPD_HARDWARE_CONFIG`` (path to a JSON file) and
``"enabled": true`` inside it. There is NO silent fallback from real to mock:
an unconfigured real controller reports itself unavailable and refuses to act.

Physical design: THREE fixed medication slots, each with its own 28BYJ-48 stepper on
its own ULN2003 driver. There is no shared carousel and no encoder.

Slot readiness is persisted in ``SPD_SLOT_STATE_FILE`` (default: ``slot_state.json`` next to
the data file) so that an interrupted cycle stays "position unknown" across restarts.

Nothing here imports GPIO libraries or touches hardware at import time.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .slots import FIXED_SLOTS

logger = logging.getLogger(__name__)

ENV_HARDWARE_MODE = "SPD_HARDWARE_MODE"
ENV_HARDWARE_CONFIG = "SPD_HARDWARE_CONFIG"
ENV_SLOT_STATE_FILE = "SPD_SLOT_STATE_FILE"
VALID_MODES = ("mock", "real")

__all__ = ["FIXED_SLOTS", "ENV_HARDWARE_MODE", "ENV_HARDWARE_CONFIG", "ENV_SLOT_STATE_FILE", "VALID_MODES",
           "HardwareConfigError", "get_hardware_mode", "load_rpi_gpio", "load_hardware_config",
           "get_slot_state_path", "get_hardware", "get_alert_controller", "set_hardware",
           "set_alert_controller", "reset_hardware", "shutdown_hardware"]

_lock = threading.RLock()
_hardware: Any = None
_alerts: Any = None


class HardwareConfigError(Exception):
    """Invalid hardware mode or unavailable hardware library."""


def get_hardware_mode() -> str:
    """Return ``"mock"`` (default) or ``"real"``; raise on any other value."""
    raw = (os.environ.get(ENV_HARDWARE_MODE) or "mock").strip().lower()
    if raw not in VALID_MODES:
        raise HardwareConfigError(f"{ENV_HARDWARE_MODE}={raw!r} is invalid; use one of {VALID_MODES}")
    return raw


def load_rpi_gpio() -> Any:
    """Lazily import RPi.GPIO (only ever called in real mode)."""
    try:
        import RPi.GPIO as GPIO  # type: ignore
    except ImportError as exc:
        raise HardwareConfigError("RPi.GPIO is not available on this machine") from exc
    return GPIO


def get_slot_state_path() -> Path:
    """Where per-slot readiness is persisted (``SPD_SLOT_STATE_FILE`` or next to the data file)."""
    env = os.environ.get(ENV_SLOT_STATE_FILE)
    if env:
        return Path(env).expanduser()
    from storage import json_storage  # lazy: keeps the hardware package import-light

    return json_storage.get_data_path().with_name("slot_state.json")


def load_hardware_config() -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Read the real-hardware JSON config. Returns ``(config, error_message)``.

    Error messages never contain file system paths (details go to the server log).
    """
    path = os.environ.get(ENV_HARDWARE_CONFIG)
    if not path:
        return None, f"{ENV_HARDWARE_CONFIG} is not set"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            config = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("Cannot read hardware config %r: %s", path, exc)
        return None, f"the hardware config file named by {ENV_HARDWARE_CONFIG} cannot be read (see server log)"
    if not isinstance(config, dict):
        return None, "the hardware config must be a JSON object"
    return config, None


def get_hardware() -> Any:
    """Shared hardware object (created lazily, once). Interface: ``slots, is_slot_ready,
    dispense_slot, stop, mark_slot_unknown, confirm_slot_recovered, get_status, cleanup``."""
    global _hardware
    with _lock:
        if _hardware is None:
            if get_hardware_mode() == "mock":
                from .mock_hardware import MockHardware

                _hardware = MockHardware()
            else:
                from .motor_controller import MotorController

                _hardware = MotorController.from_env()
            logger.info("Hardware initialized in %s mode", getattr(_hardware, "mode", "?"))
        return _hardware


def get_alert_controller() -> Any:
    """Shared alert controller (simulated in mock mode)."""
    global _alerts
    with _lock:
        if _alerts is None:
            from .alert_controller import AlertController

            _alerts = AlertController(simulated=True) if get_hardware_mode() == "mock" else AlertController.from_env()
        return _alerts


def set_hardware(hardware: Any) -> None:
    """Inject a hardware object (tests / custom wiring)."""
    global _hardware
    with _lock:
        _hardware = hardware


def set_alert_controller(alerts: Any) -> None:
    global _alerts
    with _lock:
        _alerts = alerts


def reset_hardware() -> None:
    """Forget the shared objects (they are re-created lazily on next use)."""
    global _hardware, _alerts
    with _lock:
        _hardware = None
        _alerts = None


def shutdown_hardware() -> None:
    """De-energise all motors, release GPIO (if used) and forget the shared objects."""
    with _lock:
        for obj in (_hardware, _alerts):
            if obj is None:
                continue
            try:
                if hasattr(obj, "stop"):
                    obj.stop()
                if hasattr(obj, "cleanup"):
                    obj.cleanup()
            except Exception:
                logger.exception("Error while shutting down %r", obj)
    reset_hardware()
