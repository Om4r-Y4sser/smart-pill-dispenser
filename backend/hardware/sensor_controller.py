"""OPTIONAL per-slot pill-release sensor.

The current hardware design has NO pill sensor: three 28BYJ-48 motors, three ULN2003
drivers, no encoders and no position or pill-detection inputs. Without a sensor the
dispensing result is *unverified* (the core reports ``verified: None``) - it is never
reported as physically confirmed.

This module only becomes active if a slot's config explicitly contains a
``pill_sensor`` section (a digital input that goes active when a pill passes)::

    {"pin": <int>, "active_level": "high"|"low", "pull": "up"|"down"|"off", "confirm_timeout_s": <number > 0>}

A single digital input can say "something passed"; it cannot count pills or recognise
a jam, so only ``verified True/False`` is produced - never a pill count.
Unreadable or uncertain readings are never treated as a confirmation.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, List, Optional

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 0.005


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def sensor_config_errors(name: str, cfg: Any) -> List[str]:
    if not isinstance(cfg, dict):
        return [f"{name}: must be an object"]
    errors: List[str] = []
    if not _is_int(cfg.get("pin")):
        errors.append(f"{name}.pin must be an integer")
    if cfg.get("active_level") not in ("high", "low"):
        errors.append(f"{name}.active_level must be 'high' or 'low'")
    if cfg.get("pull") not in ("up", "down", "off"):
        errors.append(f"{name}.pull must be 'up', 'down' or 'off'")
    timeout = cfg.get("confirm_timeout_s")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        errors.append(f"{name}.confirm_timeout_s must be a number > 0")
    return errors


class PillSensor:
    """Digital pill-release sensor for one slot."""

    def __init__(self, slot: int, cfg: dict, sleep: Callable[[float], None] = time.sleep) -> None:
        errors = sensor_config_errors(f"motors.{slot}.pill_sensor", cfg)
        if errors:
            raise ValueError("; ".join(errors))
        self.slot = slot
        self._cfg = cfg
        self._sleep = sleep
        self._gpio: Any = None
        self.pin: int = cfg["pin"]

    def initialize(self, gpio: Any) -> None:
        pulls = {"up": gpio.PUD_UP, "down": gpio.PUD_DOWN, "off": gpio.PUD_OFF}
        gpio.setup(self.pin, gpio.IN, pull_up_down=pulls[self._cfg["pull"]])
        self._gpio = gpio

    def read_active(self) -> Optional[bool]:
        """True/False = reading, None = unavailable (never counts as confirmation)."""
        if self._gpio is None:
            return None
        try:
            level = self._gpio.input(self.pin)
            active = self._gpio.HIGH if self._cfg["active_level"] == "high" else self._gpio.LOW
            return bool(level == active)
        except Exception:  # noqa: BLE001
            logger.exception("Pill sensor read failed for slot %s", self.slot)
            return None

    def wait_for_detection(self) -> Optional[bool]:
        """Poll up to ``confirm_timeout_s``. None if the sensor became unreadable."""
        if self._gpio is None:
            return None
        deadline = time.monotonic() + float(self._cfg["confirm_timeout_s"])
        while True:
            reading = self.read_active()
            if reading is None:
                return None
            if reading:
                return True
            if time.monotonic() >= deadline:
                return False
            self._sleep(POLL_INTERVAL_S)
