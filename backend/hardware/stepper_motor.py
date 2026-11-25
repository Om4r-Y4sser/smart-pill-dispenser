"""One 28BYJ-48 5V unipolar stepper behind one ULN2003 driver board.

A ``StepperMotor`` owns exactly four GPIO pins (ULN2003 IN1..IN4) and nothing else, so
it cannot energise another slot's motor. The controller instantiates it three times,
each with its own pins and calibration.

Stepping (ULN2003 inputs are active-HIGH: HIGH energises a coil), pin order IN1..IN4:

* ``full`` - two coils at a time, 4 phases  (nominal 2048 steps / output revolution)
* ``half`` - 8 phases                       (nominal 4096 steps / output revolution)

The nominal numbers are NOT hard-coded here: ``steps_per_revolution`` comes from the
hardware config and must be calibrated per motor under mechanical load (gearbox
ratios differ between units). Open loop: the motor reports commanded steps only.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

PINS_PER_MOTOR = 4

FULL_STEP_SEQUENCE: Tuple[Tuple[int, int, int, int], ...] = (
    (1, 1, 0, 0),
    (0, 1, 1, 0),
    (0, 0, 1, 1),
    (1, 0, 0, 1),
)
HALF_STEP_SEQUENCE: Tuple[Tuple[int, int, int, int], ...] = (
    (1, 0, 0, 0),
    (1, 1, 0, 0),
    (0, 1, 0, 0),
    (0, 1, 1, 0),
    (0, 0, 1, 0),
    (0, 0, 1, 1),
    (0, 0, 0, 1),
    (1, 0, 0, 1),
)
SEQUENCES: Dict[str, Tuple[Tuple[int, int, int, int], ...]] = {
    "full": FULL_STEP_SEQUENCE,
    "half": HALF_STEP_SEQUENCE,
}
DIRECTIONS = ("forward", "reverse")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def motor_config_errors(slot: int, cfg: Any) -> List[str]:
    """Problems in one motor's config section (empty list = valid)."""
    name = f"motors.{slot}"
    if not isinstance(cfg, dict):
        return [f"{name}: section missing"]
    errors: List[str] = []
    pins = cfg.get("pins")
    if not (isinstance(pins, list) and len(pins) == PINS_PER_MOTOR and all(_is_int(p) for p in pins)):
        errors.append(f"{name}.pins must be a list of 4 integers (ULN2003 IN1..IN4)")
    elif len(set(pins)) != PINS_PER_MOTOR:
        errors.append(f"{name}.pins must be 4 different pins")
    if cfg.get("mode") not in SEQUENCES:
        errors.append(f"{name}.mode must be 'full' or 'half'")
    if not _is_int(cfg.get("steps_per_revolution")) or cfg["steps_per_revolution"] < 1:
        errors.append(f"{name}.steps_per_revolution must be an integer >= 1")
    delay = cfg.get("step_delay_s")
    if isinstance(delay, bool) or not isinstance(delay, (int, float)) or delay <= 0:
        errors.append(f"{name}.step_delay_s must be a number > 0")
    if cfg.get("direction") not in DIRECTIONS:
        errors.append(f"{name}.direction must be 'forward' or 'reverse'")
    if not isinstance(cfg.get("calibrated"), bool):
        errors.append(f"{name}.calibrated must be true or false")
    return errors


class StepperMotor:
    """Drives one ULN2003 + 28BYJ-48 through its own four pins."""

    def __init__(self, slot: int, config: Dict[str, Any], gpio: Any,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        errors = motor_config_errors(slot, config)
        if errors:
            raise ValueError("; ".join(errors))
        self.slot = slot
        self._gpio = gpio
        self._sleep = sleep
        self.pins: Tuple[int, ...] = tuple(config["pins"])
        self.mode: str = config["mode"]
        self.steps_per_revolution: int = config["steps_per_revolution"]
        self.step_delay_s: float = float(config["step_delay_s"])
        self.direction: str = config["direction"]
        self.calibrated: bool = config["calibrated"]
        self._sequence = SEQUENCES[self.mode]
        self._phase = 0  # kept across runs so the coil sequence never jumps
        self._pin_lock = threading.Lock()

    def initialize(self) -> None:
        """Configure the four pins as outputs, all LOW (coils de-energised)."""
        for pin in self.pins:
            self._gpio.setup(pin, self._gpio.OUT, initial=self._gpio.LOW)

    def release(self) -> None:
        """De-energise all four coils. Safe to call from any thread, never raises."""
        with self._pin_lock:
            try:
                for pin in self.pins:
                    self._gpio.output(pin, self._gpio.LOW)
            except Exception:  # noqa: BLE001 - best effort, must not mask the original problem
                logger.exception("Could not release motor outputs for slot %s", self.slot)

    def _apply(self, pattern: Tuple[int, int, int, int]) -> None:
        for pin, level in zip(self.pins, pattern):  # only this motor's own pins can be written
            self._gpio.output(pin, self._gpio.HIGH if level else self._gpio.LOW)

    def run_steps(self, steps: int, stop_event: threading.Event,
                  on_step: Optional[Callable[[], None]] = None) -> Tuple[int, bool]:
        """Issue ``steps`` phase changes. Returns ``(commanded_steps_issued, interrupted)``.

        The result counts commanded steps, not verified shaft rotation. Coils are always
        released afterwards (also on error); a raised exception propagates to the caller.
        """
        delta = 1 if self.direction == "forward" else -1
        executed = 0
        try:
            for _ in range(steps):
                with self._pin_lock:
                    if stop_event.is_set():  # checked under the pin lock: no write after release()
                        return executed, True
                    self._phase = (self._phase + delta) % len(self._sequence)
                    self._apply(self._sequence[self._phase])
                executed += 1
                self._sleep(self.step_delay_s)
                if on_step is not None:
                    on_step()
            return executed, False
        finally:
            self.release()

    def info(self) -> Dict[str, Any]:
        return {"mode": self.mode, "steps_per_revolution": self.steps_per_revolution,
                "step_delay_s": self.step_delay_s, "direction": self.direction, "calibrated": self.calibrated}
