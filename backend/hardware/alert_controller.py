"""Alert abstraction: buzzer + LEDs.

* Simulated mode (``simulated=True``, used for mock hardware): only tracks state.
* Real mode: needs a config (from ``alerts`` section of the hardware config) with
  ``active_level`` ("high"/"low") and at least one pin. No pins are assumed.
  If unconfigured, every signal returns False (nothing was signalled).

Config::

    {"active_level": "high"|"low", "buzzer_pin": int|null, "led_ok_pin": int|null,
     "led_warning_pin": int|null, "led_error_pin": int|null, "beep_seconds": number (optional)}
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from . import HardwareConfigError, load_hardware_config, load_rpi_gpio

logger = logging.getLogger(__name__)

LEDS = ("ok", "warning", "error")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class AlertController:
    """Buzzer/LED signalling with the same API in simulated and real mode."""

    def __init__(self, config: Optional[dict] = None, gpio: Any = None, simulated: bool = False,
                 sleep: Callable[[float], None] = time.sleep, pin_numbering: Optional[str] = None,
                 config_error: Optional[str] = None) -> None:
        self.simulated = simulated
        self.mode = "mock" if simulated else "real"
        self._config = config
        self._config_error = config_error
        self._gpio_override = gpio
        self._gpio: Any = None
        self._pin_numbering = pin_numbering
        self._sleep = sleep
        self._lock = threading.RLock()
        self._initialized = False
        self._error: Optional[str] = None
        self._buzzer = False
        self._leds: Dict[str, bool] = {name: False for name in LEDS}
        self._last_alert: Optional[str] = None
        self.history: List[str] = []

    @classmethod
    def from_env(cls) -> "AlertController":
        config, error = load_hardware_config()
        if config is None:
            return cls(config=None, config_error=error)
        return cls(config=config.get("alerts"), pin_numbering=config.get("pin_numbering"),
                   config_error=None if config.get("alerts") else "alerts section missing")

    def configuration_errors(self) -> List[str]:
        if self.simulated:
            return []
        if not isinstance(self._config, dict):
            return [self._config_error or "alerts not configured"]
        errors: List[str] = []
        if self._config.get("active_level") not in ("high", "low"):
            errors.append("alerts.active_level must be 'high' or 'low'")
        if self._pin_numbering not in ("BCM", "BOARD"):
            errors.append("pin_numbering must be 'BCM' or 'BOARD'")
        pins = [self._config.get(k) for k in ("buzzer_pin", "led_ok_pin", "led_warning_pin", "led_error_pin")]
        if any(p is not None and not _is_int(p) for p in pins):
            errors.append("alert pins must be integers or null")
        if not any(_is_int(p) for p in pins):
            errors.append("at least one alert pin is required")
        return errors

    def _pin(self, name: str) -> Optional[int]:
        pin = (self._config or {}).get(name)
        return pin if _is_int(pin) else None

    def _ensure_ready(self) -> bool:
        if self.simulated or self._initialized:
            return True
        errors = self.configuration_errors()
        if errors:
            self._error = "Alerts not configured: " + "; ".join(errors)
            return False
        try:
            gpio = self._gpio_override or load_rpi_gpio()
            gpio.setmode(gpio.BCM if self._pin_numbering == "BCM" else gpio.BOARD)
            off = self._level(gpio, False)
            for name in ("buzzer_pin", "led_ok_pin", "led_warning_pin", "led_error_pin"):
                pin = self._pin(name)
                if pin is not None:
                    gpio.setup(pin, gpio.OUT, initial=off)
            self._gpio = gpio
        except (HardwareConfigError, Exception) as exc:  # noqa: BLE001
            self._error = f"Alert initialization failed: {exc}"
            logger.error(self._error)
            return False
        self._initialized = True
        self._error = None
        return True

    def _level(self, gpio: Any, on: bool) -> Any:
        active_high = (self._config or {}).get("active_level") == "high"
        return gpio.HIGH if on == active_high else gpio.LOW

    def _write(self, pin_name: str, on: bool) -> None:
        pin = self._pin(pin_name)
        if pin is not None and self._gpio is not None:
            self._gpio.output(pin, self._level(self._gpio, on))

    def _beep(self, count: int) -> None:
        seconds = float((self._config or {}).get("beep_seconds", 0.15))
        for _ in range(count):
            self._buzzer = True
            self._write("buzzer_pin", True)
            if not self.simulated:
                self._sleep(seconds)
            self._buzzer = False
            self._write("buzzer_pin", False)
            if not self.simulated:
                self._sleep(seconds)

    def _signal(self, led: str, beeps: int, label: str) -> bool:
        with self._lock:
            if not self._ensure_ready():
                logger.warning("Alert %r not signalled: %s", label, self._error)
                return False
            try:
                self._leds = {name: name == led for name in LEDS}
                for name in LEDS:
                    self._write(f"led_{name}_pin", self._leds[name])
                self._beep(beeps)
            except Exception:  # noqa: BLE001
                logger.exception("Alert signalling failed")
                return False
            self._last_alert = label
            self.history.append(label)
            del self.history[:-50]
            return True

    def warning(self, message: str = "") -> bool:
        """Warning indication (warning LED, two beeps)."""
        return self._signal("warning", 2, "warning")

    def dispensing_complete(self) -> bool:
        """Dispensing completed (OK LED, one beep)."""
        return self._signal("ok", 1, "dispensing_complete")

    def error(self, message: str = "") -> bool:
        """Error indication (error LED, three beeps)."""
        return self._signal("error", 3, "error")

    def clear(self) -> bool:
        """Switch all LEDs and the buzzer off."""
        with self._lock:
            if not self._ensure_ready():
                return False
            self._leds = {name: False for name in LEDS}
            self._buzzer = False
            for name in LEDS:
                self._write(f"led_{name}_pin", False)
            self._write("buzzer_pin", False)
            return True

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            errors = self.configuration_errors()
            return {
                "mode": self.mode,
                "simulated": self.simulated,
                "configured": not errors,
                "available": (not errors) and self._error is None,
                "buzzer": self._buzzer,
                "leds": dict(self._leds),
                "last_alert": self._last_alert,
                "error": self._error if not errors else "; ".join(errors),
            }

    def stop(self) -> None:
        self.clear()

    def cleanup(self) -> None:
        with self._lock:
            if self._gpio is not None:
                try:
                    self.clear()
                except Exception:
                    logger.exception("Alert clear failed")
            self._initialized = False
            self._gpio = None
