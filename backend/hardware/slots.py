"""Slot model shared by the real and the mock hardware.

The dispenser has THREE FIXED slots (1, 2, 3). Every slot has its own dispensing
mechanism driven by its own motor; nothing moves between slots.

The motors are open-loop (no encoder): the software only knows how many steps it
*commanded*. A slot is therefore only considered ``ready`` when

* its previous cycle ran to completion (mechanism assumed back at its rest position), or
* an operator confirmed that the mechanism is at its rest position (slot recovery).

After any interruption, failure or power loss during a cycle the slot becomes
``position_unknown`` and stays so - also across restarts, through the slot state
file - until recovery is confirmed. Recovery is strictly per slot.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from services.timeutil import now_cairo

logger = logging.getLogger(__name__)

#: The three fixed medication slots (slot N is driven by motor N).
FIXED_SLOTS: Tuple[int, ...] = (1, 2, 3)

STATE_READY = "ready"
STATE_UNKNOWN = "position_unknown"
STATE_IN_PROGRESS = "in_progress"

POSITION_BASIS = "commanded/assumed (open-loop: no encoder, actual rotor position is not verified)"


@dataclass
class DispenseResult:
    """Outcome of one dispensing cycle on one slot.

    ``completed`` only means that all commanded steps were issued. It is NOT proof
    that the shaft turned 360 degrees or that a pill was released. ``verified`` is
    ``None`` when no pill sensor exists, ``True``/``False`` when one reported.
    """

    slot: int
    motion_started: bool = False
    completed: bool = False
    interrupted: bool = False
    commanded_steps: int = 0
    executed_steps: int = 0
    verified: Optional[bool] = None
    error: Optional[str] = None
    code: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class SlotStateError(Exception):
    """Slot state could not be persisted or the requested transition is not allowed."""


class SlotStateStore:
    """Atomic JSON persistence of the per-slot state (``path=None`` -> memory only)."""

    def __init__(self, path: "Optional[os.PathLike[str] | str]" = None) -> None:
        self.path: Optional[Path] = Path(path) if path else None

    @property
    def persistent(self) -> bool:
        return self.path is not None

    def load(self) -> Tuple[Optional[Dict[int, Dict[str, Any]]], Optional[str]]:
        """Return ``(states, problem)``. ``states`` is None when nothing is stored."""
        if self.path is None or not self.path.exists():
            return None, None
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if not isinstance(raw, dict) or not isinstance(raw.get("slots"), dict):
                raise ValueError("unexpected structure")
            return {int(k): dict(v) for k, v in raw["slots"].items() if isinstance(v, dict)}, None
        except (OSError, ValueError, TypeError):
            logger.error("Slot state file %s is unreadable", self.path, exc_info=True)
            return None, "unreadable"

    def save(self, states: Dict[int, Dict[str, Any]]) -> None:
        if self.path is None:
            return
        payload = {"slots": {str(k): v for k, v in states.items()}}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, indent=2)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise SlotStateError("slot state could not be saved") from exc


def _entry(state: str, reason: str, cycles: int = 0, **extra: Any) -> Dict[str, Any]:
    entry = {"state": state, "reason": reason, "updated_at": now_cairo().isoformat(),
             "cycles_since_recovery": cycles}
    entry.update(extra)
    return entry


class SlotTracker:
    """Thread-safe per-slot readiness state machine (shared by real and mock hardware)."""

    def __init__(self, slots: Iterable[int] = FIXED_SLOTS, store: Optional[SlotStateStore] = None,
                 default_ready: bool = True,
                 default_reason: str = "No alignment has been recorded for this slot") -> None:
        self._lock = threading.RLock()
        self._store = store or SlotStateStore(None)
        self._slots = tuple(slots)
        loaded, problem = self._store.load()
        self._states: Dict[int, Dict[str, Any]] = {}
        changed = False
        for slot in self._slots:
            stored = (loaded or {}).get(slot)
            if problem:
                entry = _entry(STATE_UNKNOWN, "Slot state file is unreadable; operator recovery required")
                changed = True
            elif stored is None:
                entry = _entry(STATE_READY if default_ready else STATE_UNKNOWN,
                               "Initial state" if default_ready else default_reason)
            elif stored.get("state") == STATE_IN_PROGRESS:
                entry = _entry(STATE_UNKNOWN, "A cycle was interrupted by a restart or power loss; "
                               "the mechanism position is unknown", int(stored.get("cycles_since_recovery", 0)))
                changed = True
            elif stored.get("state") in (STATE_READY, STATE_UNKNOWN):
                entry = dict(stored)
                entry.setdefault("reason", "")
                entry.setdefault("cycles_since_recovery", 0)
            else:
                entry = _entry(STATE_UNKNOWN, "Stored slot state was invalid; operator recovery required")
                changed = True
            self._states[slot] = entry
        if changed:
            try:
                self._store.save(self._states)
            except SlotStateError:
                logger.error("Could not persist corrected slot state", exc_info=True)

    @property
    def slots(self) -> Tuple[int, ...]:
        return self._slots

    def _entry_for(self, slot: int) -> Dict[str, Any]:
        if slot not in self._states:
            raise ValueError(f"Unknown slot {slot!r}")
        return self._states[slot]

    def is_ready(self, slot: int) -> Tuple[bool, str]:
        """``(True, "")`` when the slot may dispense, else ``(False, reason)``."""
        with self._lock:
            entry = self._entry_for(slot)
            if entry["state"] == STATE_READY:
                return True, ""
            if entry["state"] == STATE_IN_PROGRESS:
                return False, f"Slot {slot} is currently running a cycle"
            return False, (f"Slot {slot} position is unknown ({entry.get('reason') or 'no reason recorded'}); "
                           f"operator recovery for this slot is required")

    def snapshot(self) -> Dict[int, Dict[str, Any]]:
        with self._lock:
            return {slot: {**entry, "ready": entry["state"] == STATE_READY, "position_basis": POSITION_BASIS}
                    for slot, entry in self._states.items()}

    def begin_cycle(self, slot: int, commanded_steps: int) -> None:
        """Persist ``in_progress`` BEFORE any motion; raises if not ready or not persistable."""
        with self._lock:
            entry = self._entry_for(slot)
            if entry["state"] != STATE_READY:
                raise SlotStateError(self.is_ready(slot)[1])
            previous = entry
            self._states[slot] = _entry(STATE_IN_PROGRESS, "Cycle running", entry.get("cycles_since_recovery", 0),
                                        commanded_steps=commanded_steps)
            try:
                self._store.save(self._states)
            except SlotStateError:
                self._states[slot] = previous
                raise

    def end_cycle_ok(self, slot: int) -> bool:
        """All commanded steps issued -> assumed at rest. Ignored unless still ``in_progress``
        (so a concurrent stop that already marked the slot unknown is never overwritten)."""
        with self._lock:
            entry = self._entry_for(slot)
            if entry["state"] != STATE_IN_PROGRESS:
                return False
            self._states[slot] = _entry(STATE_READY, "Cycle completed (commanded steps issued; position not verified)",
                                        entry.get("cycles_since_recovery", 0) + 1)
            try:
                self._store.save(self._states)
            except SlotStateError:
                logger.error("Could not persist completed cycle for slot %s", slot, exc_info=True)
            return True

    def mark_unknown(self, slot: int, reason: str) -> None:
        with self._lock:
            entry = self._entry_for(slot)
            self._states[slot] = _entry(STATE_UNKNOWN, reason, entry.get("cycles_since_recovery", 0))
            try:
                self._store.save(self._states)
            except SlotStateError:
                logger.error("Could not persist position-unknown state for slot %s", slot, exc_info=True)

    def confirm_recovered(self, slot: int, note: str = "") -> None:
        """Operator attests the mechanism is at its rest position. NOT verified by any sensor."""
        with self._lock:
            previous = self._entry_for(slot)
            reason = "Operator confirmed the mechanism is at its rest position (not verified by a sensor)"
            if note:
                reason += f": {note}"
            self._states[slot] = _entry(STATE_READY, reason, 0)
            try:
                self._store.save(self._states)
            except SlotStateError:
                self._states[slot] = previous
                raise
