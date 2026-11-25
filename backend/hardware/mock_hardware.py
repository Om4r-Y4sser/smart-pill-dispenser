"""Mock hardware for Windows development and tests: three independent simulated slot motors.

Mirrors the real controller's interface and rules (per-slot readiness, one motor at a time,
open loop, no verification without a pill sensor) with no GPIO and no sleeping. Tests can
inspect which motor was activated (``activations`` / ``activation_log``) and inject failures
with ``simulate()``, optionally limited to some slots (``only_slots``).
"""
from __future__ import annotations

import logging
import threading
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .slots import FIXED_SLOTS, POSITION_BASIS, DispenseResult, SlotStateError, SlotTracker

logger = logging.getLogger(__name__)


@dataclass
class MockFailures:
    """Failure switches for tests (apply to every slot unless ``only_slots`` is set)."""

    motor_fails: bool = False         # motor drive error mid-cycle -> slot position unknown
    interrupted: bool = False         # cycle interrupted mid-way -> slot position unknown
    pill_not_detected: bool = False   # only meaningful when the mock has a pill sensor
    hardware_error: bool = False      # hardware refuses every operation (no motion)
    only_slots: Optional[Set[int]] = None


class MockHardware:
    """Three simulated, independent slot motors implementing the shared hardware interface."""

    mode = "mock"

    def __init__(self, slots: Tuple[int, ...] = FIXED_SLOTS, failures: Optional[MockFailures] = None,
                 pill_sensor: bool = False, steps_per_revolution: int = 4096,
                 tracker: Optional[SlotTracker] = None,
                 motion_hook: Optional[Callable[[int], None]] = None) -> None:
        self._lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._slots = tuple(slots)
        self.failures = failures or MockFailures()
        self.pill_sensor = pill_sensor
        self.steps_per_revolution = steps_per_revolution
        self.motion_hook = motion_hook          # called mid-cycle with the slot (tests: trigger a stop)
        self._tracker = tracker or SlotTracker(self._slots, default_ready=True)
        self.calls: List[Tuple[str, Tuple[Any, ...]]] = []
        self.activation_log: List[int] = []                       # order in which motors were activated
        self.activations: Dict[int, int] = {s: 0 for s in self._slots}
        self.commanded_steps: Dict[int, int] = {s: 0 for s in self._slots}
        self._active_slot: Optional[int] = None
        self._stop_requested = False
        self._error: Optional[str] = None

    # ---- test helpers --------------------------------------------------------
    def simulate(self, **flags: Any) -> None:
        """Set failure switches, e.g. ``hw.simulate(motor_fails=True, only_slots={2})``."""
        for name, value in flags.items():
            if not hasattr(self.failures, name):
                raise AttributeError(f"Unknown failure switch {name!r}")
            setattr(self.failures, name, set(value) if name == "only_slots" and value is not None else
                    (value if name == "only_slots" else bool(value)))

    def reset_failures(self) -> None:
        self.failures = MockFailures()

    def count_calls(self, name: str) -> int:
        with self._lock:
            return sum(1 for call in self.calls if call[0] == name)

    def _record(self, name: str, *args: Any) -> None:
        self.calls.append((name, args))

    def _applies(self, slot: int) -> bool:
        only = self.failures.only_slots
        return only is None or slot in only

    # ---- shared interface ------------------------------------------------------
    def slots(self) -> Tuple[int, ...]:
        return self._slots

    def is_slot_ready(self, slot: int) -> Tuple[bool, str]:
        if slot not in self._slots:
            return False, f"Invalid slot {slot!r}; valid slots: {self._slots}"
        return self._tracker.is_ready(slot)

    def mark_slot_unknown(self, slot: int, reason: str) -> None:
        self._tracker.mark_unknown(slot, reason)

    def confirm_slot_recovered(self, slot: int, note: str = "") -> Tuple[bool, str]:
        if slot not in self._slots:
            return False, f"Invalid slot {slot!r}"
        with self._state_lock:
            if self._active_slot == slot:
                return False, f"Slot {slot} is running a cycle"
        try:
            self._tracker.confirm_recovered(slot, note)
        except SlotStateError:
            return False, f"Slot {slot} recovery could not be saved"
        return True, f"Slot {slot} marked ready on operator confirmation (alignment not verified by a sensor)"

    def dispense_slot(self, slot: int, quantity: int) -> DispenseResult:
        with self._lock:
            self._record("dispense_slot", slot, quantity)
            if slot not in self._slots or isinstance(slot, bool):
                return DispenseResult(slot=slot, error=f"Invalid slot {slot!r}", code="invalid_slot")
            if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
                return DispenseResult(slot=slot, error=f"Invalid quantity {quantity!r}", code="invalid_quantity")
            self._error = None
            if self.failures.hardware_error and self._applies(slot):
                self._error = "Simulated hardware error"
                return DispenseResult(slot=slot, error=self._error, code="hardware_unavailable")
            ready, reason = self._tracker.is_ready(slot)
            if not ready:
                return DispenseResult(slot=slot, error=reason, code="slot_not_ready")
            steps = quantity * self.steps_per_revolution
            try:
                self._tracker.begin_cycle(slot, steps)
            except SlotStateError as exc:
                return DispenseResult(slot=slot, error=str(exc), code="state_error")
            with self._state_lock:
                self._active_slot, self._stop_requested = slot, False
            self.activations[slot] += 1
            self.activation_log.append(slot)
            self.commanded_steps[slot] += steps
            try:
                if self.motion_hook is not None:
                    self.motion_hook(slot)
            finally:
                with self._state_lock:
                    stopped, self._active_slot = self._stop_requested, None
            if stopped or (self.failures.interrupted and self._applies(slot)):
                self._tracker.mark_unknown(slot, "cycle interrupted by a stop request")
                return DispenseResult(slot=slot, motion_started=True, interrupted=True, commanded_steps=steps,
                                      executed_steps=steps // 2, code="interrupted",
                                      error=f"Cycle on slot {slot} was interrupted; position unknown")
            if self.failures.motor_fails and self._applies(slot):
                self._tracker.mark_unknown(slot, "motor drive error during the cycle")
                self._error = "Simulated motor failure"
                return DispenseResult(slot=slot, motion_started=True, commanded_steps=steps,
                                      executed_steps=steps // 2, code="hardware_failure",
                                      error=f"Motor drive error on slot {slot}; position unknown")
            verified: Optional[bool] = None
            if self.pill_sensor:
                verified = not (self.failures.pill_not_detected and self._applies(slot))
            self._tracker.end_cycle_ok(slot)
            return DispenseResult(slot=slot, motion_started=True, completed=True, commanded_steps=steps,
                                  executed_steps=steps, verified=verified)

    def stop(self) -> List[int]:
        """Stop all motors; returns the slots that were running (they become position-unknown)."""
        self._record("stop")
        with self._state_lock:
            active = self._active_slot
            if active is not None:
                self._stop_requested = True
        if active is not None:
            self._tracker.mark_unknown(active, "cycle interrupted by a stop request")
        return [active] if active is not None else []

    def get_status(self) -> Dict[str, Any]:
        with self._state_lock:
            active = self._active_slot
        slots = {slot: {"slot": slot, "motor": slot, **tracked, "calibrated": True,
                        "steps_per_revolution": self.steps_per_revolution, "pill_sensor": self.pill_sensor}
                 for slot, tracked in self._tracker.snapshot().items()}
        return {"mode": "mock", "available": True, "configured": True, "simulated": True,
                "state": "dispensing" if active is not None else ("error" if self._error else "idle"),
                "active_slot": active, "position_feedback": False, "position_basis": POSITION_BASIS,
                "pill_sensor_available": self.pill_sensor, "error": self._error,
                "failures": asdict(self.failures), "slots": slots}

    def cleanup(self) -> None:
        """No resources to release in mock mode."""
