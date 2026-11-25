"""Real hardware: THREE independent 28BYJ-48 motors (one per fixed slot) on ULN2003 boards.

SAFETY / HONESTY RULES
* Disabled unless ``SPD_HARDWARE_CONFIG`` points to a JSON file with ``"enabled": true``.
  No GPIO pin, calibration value or timing is hard-coded (see ``hardware_config.example.json``).
* GPIO is imported/initialised lazily on first use, never at import time.
* Slot N is driven ONLY by motor N, through that motor's own four pins. Pins must be unique
  across all motors/sensors/alerts, otherwise the whole configuration is rejected.
* Only one motor runs at a time; a second request is refused (not queued).
* Open loop: there is no encoder. The controller knows *commanded* steps only. A slot is
  ``ready`` only after a completed cycle or an operator-confirmed recovery; after any
  interruption, failure or power loss it is ``position_unknown`` until recovered.
* Without a pill sensor nothing is ever reported as verified.

Config layout (every value comes from the real, calibrated build)::

    {"enabled": true, "pin_numbering": "BCM"|"BOARD",
     "motors": {"1": {"pins": [IN1, IN2, IN3, IN4], "mode": "full"|"half",
                      "steps_per_revolution": int, "step_delay_s": number,
                      "direction": "forward"|"reverse", "calibrated": bool,
                      "pill_sensor": {...optional...}},
                "2": {...}, "3": {...}},
     "alerts": {...optional, see alert_controller...}}
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import HardwareConfigError, get_slot_state_path, load_hardware_config, load_rpi_gpio
from .sensor_controller import PillSensor, sensor_config_errors
from .slots import (FIXED_SLOTS, POSITION_BASIS, DispenseResult, SlotStateError, SlotStateStore,
                    SlotTracker)
from .stepper_motor import StepperMotor, motor_config_errors

logger = logging.getLogger(__name__)

ALERT_PIN_KEYS = ("buzzer_pin", "led_ok_pin", "led_warning_pin", "led_error_pin")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class MotorController:
    """Real implementation of the hardware interface: three independent slot motors."""

    mode = "real"

    def __init__(self, config: Optional[dict] = None, gpio: Any = None,
                 sleep: Callable[[float], None] = time.sleep, config_error: Optional[str] = None,
                 state_store: Optional[SlotStateStore] = None) -> None:
        self._config = config
        self._config_error = config_error
        self._gpio_override = gpio
        self._gpio: Any = None
        self._sleep = sleep
        self._motion_lock = threading.Lock()   # one motor at a time
        self._state_lock = threading.Lock()    # guards the active-slot/stop-event pair
        self._active_slot: Optional[int] = None
        self._active_event: Optional[threading.Event] = None
        self._motors: Dict[int, StepperMotor] = {}
        self._sensors: Dict[int, PillSensor] = {}
        self._initialized = False
        self._error: Optional[str] = None
        self._tracker = SlotTracker(
            FIXED_SLOTS, state_store, default_ready=False,
            default_reason="No alignment has been recorded; the operator must confirm the mechanism "
                           "is at its rest position (slot recovery) before first use")

    @classmethod
    def from_env(cls) -> "MotorController":
        config, error = load_hardware_config()
        return cls(config=config, config_error=error, state_store=SlotStateStore(get_slot_state_path()))

    # ---- configuration -----------------------------------------------------
    def configuration_errors(self) -> List[str]:
        if self._config is None:
            return [self._config_error or "no hardware configuration provided"]
        cfg = self._config
        errors: List[str] = []
        if cfg.get("enabled") is not True:
            errors.append('real hardware not explicitly enabled ("enabled": true required)')
        if cfg.get("pin_numbering") not in ("BCM", "BOARD"):
            errors.append("pin_numbering must be 'BCM' or 'BOARD'")
        motors = cfg.get("motors")
        if not isinstance(motors, dict):
            return errors + ["motors section missing"]
        expected = {str(s) for s in FIXED_SLOTS}
        for key in sorted(set(motors) - expected):
            errors.append(f"motors.{key}: unknown slot (the design has exactly slots {', '.join(sorted(expected))})")
        owners: Dict[int, str] = {}

        def claim(pin: Any, owner: str) -> None:
            if _is_int(pin):
                if pin in owners:
                    errors.append(f"GPIO pin {pin} is assigned to both {owners[pin]} and {owner}")
                else:
                    owners[pin] = owner

        for slot in FIXED_SLOTS:
            motor_cfg = motors.get(str(slot))
            errors.extend(motor_config_errors(slot, motor_cfg))
            if isinstance(motor_cfg, dict):
                for index, pin in enumerate(motor_cfg.get("pins") or [], start=1):
                    claim(pin, f"motor {slot} IN{index}")
                if motor_cfg.get("pill_sensor") is not None:
                    errors.extend(sensor_config_errors(f"motors.{slot}.pill_sensor", motor_cfg["pill_sensor"]))
                    claim((motor_cfg["pill_sensor"] or {}).get("pin") if isinstance(motor_cfg["pill_sensor"], dict) else None,
                          f"pill sensor {slot}")
        alerts = cfg.get("alerts")
        if isinstance(alerts, dict):
            for key in ALERT_PIN_KEYS:
                claim(alerts.get(key), f"alerts.{key}")
        return errors

    def _motor_cfg(self, slot: int) -> Dict[str, Any]:
        return self._config["motors"][str(slot)]  # type: ignore[index]

    # ---- initialisation ----------------------------------------------------
    def _ensure_ready(self) -> bool:
        """Lazily set up GPIO and the three motors. False = refuse to do anything physical."""
        if self._initialized:
            return True
        errors = self.configuration_errors()
        if errors:
            self._error = "Real hardware not configured: " + "; ".join(errors)
            return False
        try:
            gpio = self._gpio_override or load_rpi_gpio()
            gpio.setmode(gpio.BCM if self._config["pin_numbering"] == "BCM" else gpio.BOARD)  # type: ignore[index]
            motors: Dict[int, StepperMotor] = {}
            sensors: Dict[int, PillSensor] = {}
            for slot in FIXED_SLOTS:
                motor = StepperMotor(slot, self._motor_cfg(slot), gpio, self._sleep)
                motor.initialize()
                motors[slot] = motor
                sensor_cfg = self._motor_cfg(slot).get("pill_sensor")
                if sensor_cfg is not None:
                    sensor = PillSensor(slot, sensor_cfg, self._sleep)
                    sensor.initialize(gpio)
                    sensors[slot] = sensor
        except (HardwareConfigError, Exception):  # noqa: BLE001 - report, never pretend
            logger.exception("Hardware initialisation failed")
            self._error = "Hardware initialisation failed (see server log)"
            return False
        self._gpio, self._motors, self._sensors = gpio, motors, sensors
        self._initialized = True
        self._error = None
        return True

    # ---- readiness ---------------------------------------------------------
    def slots(self) -> Tuple[int, ...]:
        return FIXED_SLOTS

    def is_slot_ready(self, slot: int) -> Tuple[bool, str]:
        """Whether slot ``slot`` may dispense now. Per slot - no shared state between slots."""
        if not _is_int(slot) or slot not in FIXED_SLOTS:
            return False, f"Invalid slot {slot!r}; valid slots: {FIXED_SLOTS}"
        errors = self.configuration_errors()
        if errors:
            return False, "Hardware not configured: " + "; ".join(errors)
        if not self._motor_cfg(slot)["calibrated"]:
            return False, f"The motor of slot {slot} is not marked calibrated in the hardware configuration"
        return self._tracker.is_ready(slot)

    def mark_slot_unknown(self, slot: int, reason: str) -> None:
        self._tracker.mark_unknown(slot, reason)

    def confirm_slot_recovered(self, slot: int, note: str = "") -> Tuple[bool, str]:
        """Operator attests that slot ``slot``'s mechanism is at its rest position."""
        if not _is_int(slot) or slot not in FIXED_SLOTS:
            return False, f"Invalid slot {slot!r}"
        errors = self.configuration_errors()
        if errors:
            return False, "Hardware not configured: " + "; ".join(errors)
        if not self._motor_cfg(slot)["calibrated"]:
            return False, f"The motor of slot {slot} must be calibrated first (hardware configuration)"
        with self._state_lock:
            if self._active_slot == slot:
                return False, f"Slot {slot} is running a cycle"
        try:
            self._tracker.confirm_recovered(slot, note)
        except SlotStateError:
            return False, f"Slot {slot} recovery could not be saved; it stays position-unknown"
        return True, f"Slot {slot} marked ready on operator confirmation (alignment not verified by a sensor)"

    # ---- motion ------------------------------------------------------------
    def _refuse(self, slot: Any, error: str, code: str) -> DispenseResult:
        return DispenseResult(slot=slot, motion_started=False, error=error, code=code)

    def dispense_slot(self, slot: int, quantity: int) -> DispenseResult:
        """Run slot ``slot``'s own motor for ``quantity`` full revolutions (one pill per revolution).

        Only that motor's four pins are driven. ``completed=True`` means all commanded steps
        were issued; it does not prove the rotation or a pill release (see ``verified``).
        """
        if not _is_int(slot) or slot not in FIXED_SLOTS:
            return self._refuse(slot, f"Invalid slot {slot!r}; valid slots: {FIXED_SLOTS}", "invalid_slot")
        if not _is_int(quantity) or quantity < 1:
            return self._refuse(slot, f"Invalid quantity {quantity!r}", "invalid_quantity")
        if not self._motion_lock.acquire(blocking=False):
            return self._refuse(slot, "Another motor is running; only one motor may run at a time", "busy")
        try:
            return self._dispense_locked(slot, quantity)
        finally:
            self._motion_lock.release()

    def _dispense_locked(self, slot: int, quantity: int) -> DispenseResult:
        if not self._ensure_ready():
            return self._refuse(slot, self._error or "Hardware unavailable", "hardware_unavailable")
        ready, reason = self.is_slot_ready(slot)
        if not ready:
            return self._refuse(slot, reason, "slot_not_ready")
        motor = self._motors[slot]
        if motor.slot != slot:  # defensive: wrong-motor safeguard
            return self._refuse(slot, f"Internal motor mapping error for slot {slot}", "hardware_failure")
        sensor = self._sensors.get(slot)
        if sensor is not None and sensor.read_active() is not False:
            return self._refuse(slot, f"Pill sensor of slot {slot} is unreadable or already active", "sensor_fault")

        steps = quantity * motor.steps_per_revolution
        seen = {"pill": False}

        def sample() -> None:
            if sensor is not None and sensor.read_active() is True:
                seen["pill"] = True

        event = threading.Event()
        try:
            self._tracker.begin_cycle(slot, steps)  # persisted BEFORE any motion
        except SlotStateError:
            logger.exception("Could not record the cycle start for slot %s", slot)
            return self._refuse(slot, f"Slot {slot} state could not be saved; not moving the motor", "state_error")
        with self._state_lock:
            self._active_slot, self._active_event = slot, event
        try:
            executed, interrupted = motor.run_steps(steps, event, on_step=sample if sensor else None)
        except Exception:  # noqa: BLE001
            logger.exception("Motor drive error on slot %s", slot)
            self._tracker.mark_unknown(slot, "motor drive error during the cycle")
            return DispenseResult(slot=slot, motion_started=True, commanded_steps=steps,
                                  error=f"Motor drive error on slot {slot} (see server log); position unknown",
                                  code="hardware_failure")
        finally:
            with self._state_lock:
                stopped = event.is_set()
                self._active_slot, self._active_event = None, None
        if interrupted or stopped:
            self._tracker.mark_unknown(slot, "cycle interrupted by a stop request")
            return DispenseResult(slot=slot, motion_started=True, interrupted=True, commanded_steps=steps,
                                  executed_steps=executed, error=f"Cycle on slot {slot} was interrupted; position unknown",
                                  code="interrupted")
        verified: Optional[bool] = None
        if sensor is not None:
            detected = True if seen["pill"] else sensor.wait_for_detection()
            verified = detected is True
        self._tracker.end_cycle_ok(slot)
        return DispenseResult(slot=slot, motion_started=True, completed=True, commanded_steps=steps,
                              executed_steps=executed, verified=verified)

    def calibration_rotate(self, slot: int, steps: int) -> DispenseResult:
        """OPERATOR TOOL: rotate ONE motor by an arbitrary number of commanded steps to measure the
        real shaft rotation. Allowed while ``calibrated`` is false. Always leaves the slot
        position-unknown afterwards (the operator must re-align and confirm recovery)."""
        if not _is_int(slot) or slot not in FIXED_SLOTS or not _is_int(steps) or steps < 1:
            return self._refuse(slot, "Invalid slot or step count", "invalid_slot")
        if not self._motion_lock.acquire(blocking=False):
            return self._refuse(slot, "Another motor is running", "busy")
        try:
            if not self._ensure_ready():
                return self._refuse(slot, self._error or "Hardware unavailable", "hardware_unavailable")
            motor = self._motors[slot]
            event = threading.Event()
            with self._state_lock:
                self._active_slot, self._active_event = slot, event
            try:
                self._tracker.mark_unknown(slot, "calibration rotation performed; re-align the mechanism and confirm")
                executed, interrupted = motor.run_steps(steps, event)
            except Exception:  # noqa: BLE001
                logger.exception("Calibration rotation failed on slot %s", slot)
                return DispenseResult(slot=slot, motion_started=True, commanded_steps=steps,
                                      error="Motor drive error (see server log)", code="hardware_failure")
            finally:
                with self._state_lock:
                    self._active_slot, self._active_event = None, None
            return DispenseResult(slot=slot, motion_started=True, completed=not interrupted, interrupted=interrupted,
                                  commanded_steps=steps, executed_steps=executed)
        finally:
            self._motion_lock.release()

    def stop(self) -> List[int]:
        """Stop immediately (never waits for the motion lock). Releases all motor outputs and
        marks an interrupted slot position-unknown. Returns the slots that were running.

        Software stop only: it is NOT a safety-rated emergency stop and has not been verified on
        the physical hardware.
        """
        with self._state_lock:
            active, event = self._active_slot, self._active_event
            if event is not None:
                event.set()
        for motor in list(self._motors.values()):
            motor.release()
        if active is not None:
            self._tracker.mark_unknown(active, "cycle interrupted by a stop request")
        return [active] if active is not None else []

    # ---- status ------------------------------------------------------------
    def get_status(self) -> Dict[str, Any]:
        errors = self.configuration_errors()
        configured = not errors
        with self._state_lock:
            active = self._active_slot
        if not configured or (not self._initialized and self._error is not None):
            state = "offline"
        elif active is not None:
            state = "dispensing"
        else:
            state = "idle"
        slots: Dict[int, Dict[str, Any]] = {}
        for slot, tracked in self._tracker.snapshot().items():
            info: Dict[str, Any] = {"slot": slot, "motor": slot, **tracked, "pill_sensor": False, "calibrated": False}
            if configured:
                motor_cfg = self._motor_cfg(slot)
                info.update({"mode": motor_cfg["mode"], "steps_per_revolution": motor_cfg["steps_per_revolution"],
                             "direction": motor_cfg["direction"], "calibrated": motor_cfg["calibrated"],
                             "pill_sensor": motor_cfg.get("pill_sensor") is not None})
            slots[slot] = info
        return {
            "mode": "real",
            "available": configured and (self._initialized or self._error is None),
            "configured": configured,
            "state": state,
            "initialized": self._initialized,
            "active_slot": active,
            "position_feedback": False,
            "position_basis": POSITION_BASIS,
            "pill_sensor_available": configured and any(self._motor_cfg(s).get("pill_sensor") is not None
                                                        for s in FIXED_SLOTS),
            "error": self._error if configured else ("Real hardware not configured: " + "; ".join(errors)),
            "configuration_errors": errors,
            "slots": slots,
        }

    def cleanup(self) -> None:
        """De-energise all motors and release GPIO pins (real mode only)."""
        for motor in list(self._motors.values()):
            motor.release()
        if self._gpio is not None:
            try:
                self._gpio.cleanup()
            except Exception:  # noqa: BLE001
                logger.exception("GPIO cleanup failed")
        self._initialized = False
        self._gpio = None
        self._motors, self._sensors = {}, {}
