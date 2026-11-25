"""Dispensing workflow, dose state transitions, emergency stop, slot recovery and events.

Core logic only: no FastAPI / WebSocket imports. Events are delivered through an optional
callback registered with ``set_event_publisher``.

Physical design: THREE fixed slots; slot N is driven by its own motor N (28BYJ-48 + ULN2003).
Nothing moves between slots. A dispensing cycle activates ONLY the motor of the medication's
slot, for ``quantity_per_dose`` full revolutions (one pill per revolution by mechanical design).

Honesty rules
* Motors are open-loop: ``dispensed`` in a dose log means "the commanded cycle ran to completion".
  Unless a pill sensor reports, the result is explicitly UNVERIFIED (``verified: None``).
* A slot whose mechanism position is uncertain (interrupted cycle, motor error, power loss,
  never aligned) refuses to dispense until an operator recovers THAT slot.

Occurrence identity: ``(schedule_id, scheduled_at)`` where ``scheduled_at`` is normalized to
Cairo time, minute precision. If ``scheduled_at`` is None the occurrence is *today's*
occurrence of the schedule (today's date + schedule time), so repeated manual requests for
the same day are deduplicated too. Any existing dose log for an occurrence blocks a new attempt,
EXCEPT a ``failed`` log whose message starts with ``NO_MOTION_PREFIX`` (nothing moved, so a retry
reuses that log and cannot double-dispense).

All dispensing is serialized by one process-wide lock (one physical device) and the duplicate
check happens inside that lock before any hardware call. ``emergency_stop`` deliberately does
NOT take that lock so it can interrupt a running cycle.
"""
from __future__ import annotations

import logging
import os
import threading
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from hardware import FIXED_SLOTS, get_alert_controller, get_hardware, get_hardware_mode
from services.timeutil import (CAIRO, DateTimeLike, now_cairo, occurrence_key, parse_date,
                               parse_hhmm, to_cairo)
from storage import json_storage

logger = logging.getLogger(__name__)

EventPublisher = Callable[[str, Dict[str, Any]], None]

ENV_MAX_LATE = "SPD_MAX_LATE_SECONDS"
ENV_MAX_EARLY = "SPD_MAX_EARLY_SECONDS"
DEFAULT_MAX_LATE_SECONDS = 300
DEFAULT_MAX_EARLY_SECONDS = 300

#: Dose-log message prefix for failures where NO motor activity happened (safe to retry).
NO_MOTION_PREFIX = "Not dispensed (no motor activity): "

STOP_NOTE = ("Software stop only: it releases the motor outputs through the hardware layer but is NOT a certified "
             "or safety-rated emergency stop and has not been verified on the physical hardware. "
             "Use the physical power switch in an emergency.")
UNVERIFIED_NOTE = ("Pill release was NOT verified: no pill sensor is installed and the motor is open-loop, so only "
                   "the commanded rotation is known.")

_DISPENSE_LOCK = threading.RLock()
_publisher: Optional[EventPublisher] = None
_KEEP = object()


# --------------------------------------------------------------------- events
def set_event_publisher(callback: Optional[EventPublisher]) -> None:
    """Register ``callback(event: str, data: dict)``; pass None to unregister."""
    global _publisher
    _publisher = callback


def _publish(event: str, data: Dict[str, Any]) -> None:
    """Deliver an event; never lets a publisher failure break the workflow."""
    callback = _publisher
    if callback is None:
        return
    try:
        callback(event, dict(data))
    except Exception:  # noqa: BLE001
        logger.exception("Event publisher failed for event %r (ignored)", event)


def _alert(kind: str, message: str = "") -> None:
    try:
        controller = get_alert_controller()
        method = getattr(controller, kind)
        method(message) if kind in ("warning", "error") else method()
    except Exception:  # noqa: BLE001
        logger.exception("Alert %r failed (ignored)", kind)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# -------------------------------------------------------------------- helpers
def _result(success: bool, status: str, message: str, ctx: Dict[str, Any], code: str, **extra: Any) -> Dict[str, Any]:
    dose = ctx.get("dose") or {}
    result = {
        "success": success,
        "dose_id": extra.pop("dose_id", dose.get("id")),
        "schedule_id": ctx.get("schedule_id"),
        "medication_id": ctx.get("medication_id"),
        "scheduled_at": ctx.get("scheduled_at"),
        "slot": ctx.get("slot"),
        "status": status,
        "code": code,
        "message": message,
    }
    result.update(extra)
    return result


def _payload(ctx: Dict[str, Any], **extra: Any) -> Dict[str, Any]:
    data = {
        "dose_id": (ctx.get("dose") or {}).get("id"),
        "schedule_id": ctx.get("schedule_id"),
        "medication_id": ctx.get("medication_id"),
        "scheduled_at": ctx.get("scheduled_at"),
        "timestamp": now_cairo().isoformat(),
    }
    data.update(extra)
    return data


def _set_device(status: str, current_slot: Any = _KEEP, last_operation: Any = _KEEP) -> Dict[str, Any]:
    updates: Dict[str, Any] = {"status": status}
    if current_slot is not _KEEP:
        updates["current_slot"] = current_slot
    if last_operation is not _KEEP:
        updates["last_operation"] = last_operation
    device = json_storage.update_device(updates)
    _publish("device_status_changed", {"device": device, "timestamp": now_cairo().isoformat()})
    return device


def _update_dose(dose_id: str, **updates: Any) -> Dict[str, Any]:
    updated = json_storage.update_item("dose_logs", dose_id, updates)
    if updated is None:
        raise json_storage.StorageError(f"Dose log {dose_id} disappeared during processing")
    return updated


def _reject(ctx: Dict[str, Any], message: str) -> Dict[str, Any]:
    """Validation failure before any dose log / hardware activity."""
    logger.warning("Dispense rejected: %s", message)
    return _result(False, "failed", message, ctx, "validation")


def _fail(ctx: Dict[str, Any], message: str, code: str, *, sensor_alert: bool = False,
          no_motion: bool = False) -> Dict[str, Any]:
    """Fail-safe path: stop hardware (if it may have moved), record the failure, set device error, notify."""
    if no_motion:
        message = NO_MOTION_PREFIX + message
    logger.error("Dispensing failed (schedule=%s, slot=%s, code=%s): %s",
                 ctx.get("schedule_id"), ctx.get("slot"), code, message)
    hw = ctx.get("hw")
    if hw is not None and not no_motion:
        try:
            hw.stop()
        except Exception:  # noqa: BLE001
            logger.exception("hardware.stop() failed while handling a failure")
    dose = ctx.get("dose")
    if dose:
        try:
            ctx["dose"] = _update_dose(dose["id"], status="failed", message=message)
        except Exception:  # noqa: BLE001
            logger.exception("Could not record failed dose %s", dose.get("id"))
    try:
        _set_device("error", current_slot=ctx["slot"] if ctx.get("slot") else _KEEP,
                    last_operation=f"Dispensing failed: {message}")
    except Exception:  # noqa: BLE001
        logger.exception("Could not update device state to error")
    if sensor_alert:
        _publish("sensor_alert", _payload(ctx, message=message, slot=ctx.get("slot")))
    _publish("dispensing_failed", _payload(ctx, status="failed", message=message, slot=ctx.get("slot")))
    _alert("error", message)
    return _result(False, "failed", message, ctx, code)


# ----------------------------------------------------------------- main flow
def dispense_medication(schedule_id: str, scheduled_at: Optional[DateTimeLike] = None) -> Dict[str, Any]:
    """Run the dispensing workflow for one schedule occurrence on the medication's own slot motor.

    Returns a dict with ``success``, ``dose_id``, ``schedule_id``, ``medication_id``, ``scheduled_at``,
    ``slot``, ``status``, ``code`` and ``message`` (plus ``duplicate: True`` when the occurrence was
    already processed; ``verified``/``verification``/``commanded_steps``/``executed_steps`` on a
    completed cycle). ``code`` is one of: dispensed, duplicate, missed, validation, slot_not_ready,
    hardware_unavailable, hardware_failure, interrupted, pill_not_detected. Never raises for
    expected failures.
    """
    ctx: Dict[str, Any] = {"schedule_id": schedule_id, "dose": None, "hw": None}
    with _DISPENSE_LOCK:
        try:
            return _run(schedule_id, scheduled_at, ctx)
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected error while dispensing")
            if ctx.get("dose") is None:
                return _reject(ctx, "Unexpected internal error (see server log)")
            _mark_slot_unknown(ctx, "unexpected error during a dispensing cycle")
            return _fail(ctx, "Unexpected internal error (see server log); the slot position is now unknown",
                         "hardware_failure", sensor_alert=True)


def _mark_slot_unknown(ctx: Dict[str, Any], reason: str) -> None:
    hw, slot = ctx.get("hw"), ctx.get("slot")
    if hw is None or not slot:
        return
    try:
        hw.mark_slot_unknown(slot, reason)
    except Exception:  # noqa: BLE001
        logger.exception("Could not mark slot %s position-unknown", slot)


def _log_key(log: Dict[str, Any]) -> str:
    try:
        return occurrence_key(log.get("scheduled_at"))
    except (TypeError, ValueError):
        return str(log.get("scheduled_at"))


def _run(schedule_id: str, scheduled_at: Optional[DateTimeLike], ctx: Dict[str, Any]) -> Dict[str, Any]:
    # Step 1 - validate -------------------------------------------------------
    schedule = json_storage.get_by_id("schedules", schedule_id)
    if schedule is None:
        return _reject(ctx, f"Schedule {schedule_id!r} not found")
    ctx["medication_id"] = schedule.get("medication_id")
    if not schedule.get("enabled", False):
        return _reject(ctx, "Schedule is disabled")
    explicit = scheduled_at is not None
    try:
        if explicit:
            occurrence = to_cairo(scheduled_at).replace(second=0, microsecond=0)  # type: ignore[arg-type]
        else:
            occurrence = datetime.combine(now_cairo().date(), parse_hhmm(schedule["time"]), tzinfo=CAIRO)
        start = parse_date(schedule["start_date"])
        end = parse_date(schedule["end_date"]) if schedule.get("end_date") else None
    except (KeyError, TypeError, ValueError) as exc:
        return _reject(ctx, f"Invalid schedule or scheduled_at: {exc}")
    key = occurrence.isoformat()
    ctx["scheduled_at"] = key
    if occurrence.date() < start or (end is not None and occurrence.date() > end):
        return _reject(ctx, "Occurrence is outside the schedule's date range")
    days = schedule.get("days")
    if not isinstance(days, list) or occurrence.weekday() not in days:
        return _reject(ctx, "Schedule is not active on this weekday")
    medication = json_storage.get_by_id("medications", schedule.get("medication_id"))
    if medication is None:
        return _reject(ctx, "Medication referenced by the schedule does not exist")
    if not medication.get("active", False):
        return _reject(ctx, "Medication is not active")
    slot, quantity = medication.get("slot"), medication.get("quantity_per_dose")
    if not isinstance(slot, int) or isinstance(slot, bool) or slot not in FIXED_SLOTS:
        return _reject(ctx, f"Medication slot {slot!r} is not one of the fixed slots {FIXED_SLOTS}")
    if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
        return _reject(ctx, f"Medication has an invalid quantity_per_dose: {quantity!r}")
    ctx["slot"] = slot

    # Step 2 - duplicate protection (before ANY physical operation) -----------------
    retry_log: Optional[Dict[str, Any]] = None
    for log in json_storage.get_all("dose_logs"):
        if log.get("schedule_id") == schedule_id and _log_key(log) == key:
            if log.get("status") == "failed" and str(log.get("message") or "").startswith(NO_MOTION_PREFIX):
                retry_log = log  # nothing moved last time: safe to retry on the same log
                break
            msg = f"Occurrence already processed (status: {log.get('status')}); not dispensing again"
            logger.warning("Duplicate dispense request ignored: schedule=%s occurrence=%s", schedule_id, key)
            return _result(False, str(log.get("status")), msg, ctx, "duplicate",
                           dose_id=log.get("id"), duplicate=True)

    # Overdue / far-future guard (explicit scheduled_at only): never catch up old doses
    if explicit:
        delta = (now_cairo() - occurrence).total_seconds()
        if delta > _env_int(ENV_MAX_LATE, DEFAULT_MAX_LATE_SECONDS):
            message = f"Occurrence is overdue by {int(delta)}s; not dispensing automatically"
            if retry_log is not None:
                return _reject(ctx, message)
            ctx["dose"] = json_storage.create_item("dose_logs", {
                "id": str(uuid.uuid4()), "schedule_id": schedule_id, "medication_id": medication["id"],
                "scheduled_at": key, "dispensed_at": None, "taken_at": None, "status": "missed",
                "message": message})
            logger.warning(message)
            return _result(False, "missed", message, ctx, "missed")
        if -delta > _env_int(ENV_MAX_EARLY, DEFAULT_MAX_EARLY_SECONDS):
            return _reject(ctx, "Occurrence is in the future; not dispensing early")

    # Step 3 - dose log, hardware, readiness of THIS slot --------------------------------
    if retry_log is not None:
        ctx["dose"] = _update_dose(retry_log["id"], status="pending", message="Retrying after a failure without motor activity")
    else:
        ctx["dose"] = json_storage.create_item("dose_logs", {
            "id": str(uuid.uuid4()), "schedule_id": schedule_id, "medication_id": medication["id"],
            "scheduled_at": key, "dispensed_at": None, "taken_at": None, "status": "pending", "message": ""})
    try:
        hw = get_hardware()
    except Exception:  # noqa: BLE001
        logger.exception("Hardware could not be initialised")
        return _fail(ctx, "Hardware unavailable: invalid configuration or missing library (see server log)",
                     "hardware_unavailable", sensor_alert=True, no_motion=True)
    ctx["hw"] = hw
    try:
        hw_status = hw.get_status()
        ready, reason = hw.is_slot_ready(slot)
    except Exception:  # noqa: BLE001
        logger.exception("Could not read hardware readiness")
        return _fail(ctx, "Hardware status could not be read (see server log)", "hardware_unavailable",
                     sensor_alert=True, no_motion=True)
    if not hw_status.get("available", False):
        return _fail(ctx, reason or "Hardware is not available", "hardware_unavailable",
                     sensor_alert=True, no_motion=True)
    if not ready:
        return _fail(ctx, reason, "slot_not_ready", sensor_alert=True, no_motion=True)

    # Step 4 - activate ONLY this slot's motor -----------------------------------------------
    ctx["dose"] = _update_dose(ctx["dose"]["id"], status="dispensing", message=f"Activating the motor of slot {slot}")
    _set_device("dispensing", current_slot=slot,
                last_operation=f"Dispensing {medication.get('name')} from slot {slot} (motor {slot})")
    _publish("dispensing_started", _payload(ctx, status="dispensing", slot=slot))
    try:
        outcome = hw.dispense_slot(slot, quantity)
    except Exception:  # noqa: BLE001
        logger.exception("dispense_slot raised")
        _mark_slot_unknown(ctx, "motor error during a dispensing cycle")
        return _fail(ctx, f"Motor error while dispensing from slot {slot} (see server log); the slot position is "
                     f"now unknown and needs recovery", "hardware_failure", sensor_alert=True)

    # Step 5 - evaluate (software-reported result; nothing here is physically verified) --------
    if not outcome.motion_started:
        code = "hardware_unavailable" if outcome.code == "hardware_unavailable" else "slot_not_ready"
        return _fail(ctx, outcome.error or "Slot motor refused to start", code, sensor_alert=True, no_motion=True)
    if outcome.interrupted:
        return _fail(ctx, f"Dispensing on slot {slot} was interrupted ({outcome.executed_steps} of "
                     f"{outcome.commanded_steps} commanded steps issued); the slot position is unknown and "
                     f"needs recovery", "interrupted", sensor_alert=True)
    if not outcome.completed:
        return _fail(ctx, outcome.error or f"Motor of slot {slot} failed; the slot position is unknown and needs recovery",
                     "hardware_failure", sensor_alert=True)
    if outcome.verified is False:
        return _fail(ctx, "The motor completed its commanded cycle but the pill sensor did not detect a pill; "
                     "verify the medication manually", "pill_not_detected", sensor_alert=True)

    verification = "sensor" if outcome.verified is True else "none"
    if outcome.verified is True:
        message = "Dispensing cycle completed; pill release confirmed by the pill sensor"
    else:
        message = f"Dispensing cycle completed ({outcome.commanded_steps} commanded steps on slot {slot}). {UNVERIFIED_NOTE}"

    # Step 6 - complete (NOT taken) ---------------------------------------------------------------
    dispensed_at = now_cairo().isoformat()
    ctx["dose"] = _update_dose(ctx["dose"]["id"], status="dispensed", dispensed_at=dispensed_at, message=message)
    _set_device("idle", current_slot=slot,
                last_operation=f"Cycle completed for {medication.get('name')} on slot {slot} at {dispensed_at}")
    extras = {"verified": outcome.verified, "verification": verification,
              "commanded_steps": outcome.commanded_steps, "executed_steps": outcome.executed_steps}
    _publish("dispensing_completed", _payload(ctx, status="dispensed", dispensed_at=dispensed_at, slot=slot, **extras))
    _alert("dispensing_complete")
    return _result(True, "dispensed", message, ctx, "dispensed", dispensed_at=dispensed_at, **extras)


# ------------------------------------------------------------ dose confirmation
def confirm_dose_taken(dose_id: str) -> Dict[str, Any]:
    """User explicitly confirms the dose was taken (only valid for ``dispensed`` doses)."""
    with _DISPENSE_LOCK:
        dose = json_storage.get_by_id("dose_logs", dose_id)
        if dose is None:
            return {"success": False, "dose_id": dose_id, "status": None, "code": "not_found",
                    "message": f"Dose {dose_id!r} not found"}
        base = {"dose_id": dose_id, "schedule_id": dose.get("schedule_id"),
                "medication_id": dose.get("medication_id")}
        if dose.get("status") != "dispensed":
            return {"success": False, **base, "status": dose.get("status"), "code": "invalid_state",
                    "message": f"Only dispensed doses can be confirmed as taken (current status: {dose.get('status')})"}
        taken_at = now_cairo().isoformat()
        updated = _update_dose(dose_id, status="taken", taken_at=taken_at, message="Dose confirmed as taken")
        _publish("dose_taken", {**base, "status": "taken", "taken_at": taken_at,
                                "scheduled_at": updated.get("scheduled_at"), "timestamp": taken_at})
        return {"success": True, **base, "status": "taken", "taken_at": taken_at, "code": "taken",
                "message": "Dose confirmed as taken"}


# --------------------------------------------------- emergency stop & recovery
def emergency_stop() -> Dict[str, Any]:
    """Stop all slot motors through the hardware abstraction (does NOT wait for the dispense lock).

    Releases all motor outputs, marks the interrupted slot (if any) position-unknown so it cannot
    dispense again until THAT slot is recovered, updates the device status and publishes
    ``device_status_changed``. Software stop only - see ``STOP_NOTE``.
    """
    timestamp = now_cairo().isoformat()
    try:
        interrupted: List[int] = list(get_hardware().stop() or [])
    except Exception:  # noqa: BLE001
        logger.exception("Emergency stop failed")
        return {"success": False, "code": "stop_failed", "interrupted_slots": [], "timestamp": timestamp,
                "message": "The stop command could not be confirmed. Use the physical power switch.",
                "note": STOP_NOTE}
    try:
        if interrupted:
            slot = interrupted[0]
            device = _set_device("error", current_slot=slot,
                                 last_operation=f"Emergency stop during a cycle on slot {slot}; position unknown")
        else:
            device = json_storage.update_device({"last_operation": "Stop requested; no motor was running"})
            _publish("device_status_changed", {"device": device, "timestamp": timestamp})
        _publish("device_status_changed", {"device": device, "reason": "emergency_stop",
                                           "interrupted_slots": interrupted, "timestamp": timestamp})
    except Exception:  # noqa: BLE001
        logger.exception("Could not record the emergency stop")
    _alert("warning", "Emergency stop")
    if interrupted:
        message = (f"Stop command sent: motor outputs released. Interrupted slot(s) {interrupted} are now "
                   f"position-unknown and must be recovered individually before they can dispense again.")
    else:
        message = "Stop command sent: motor outputs released. No motor was running."
    return {"success": True, "code": "stopped", "interrupted_slots": interrupted, "timestamp": timestamp,
            "message": message, "note": STOP_NOTE}


def recover_slot(slot: Any, operator_confirmed_aligned: Any, note: str = "") -> Dict[str, Any]:
    """Mark ONE slot ready again after the operator physically aligned/checked its mechanism.

    There is no sensor feedback: this records the operator's attestation, it does not verify it.
    Recovery is per slot; no other slot is affected.
    """
    if isinstance(slot, bool) or not isinstance(slot, int) or slot not in FIXED_SLOTS:
        return {"success": False, "code": "invalid_slot", "slot": slot,
                "message": f"Invalid slot {slot!r}; valid slots: {FIXED_SLOTS}"}
    if operator_confirmed_aligned is not True:
        return {"success": False, "code": "confirmation_required", "slot": slot,
                "message": "The operator must confirm that the slot's mechanism is at its rest position"}
    if not _DISPENSE_LOCK.acquire(blocking=False):
        return {"success": False, "code": "busy", "slot": slot, "message": "A dispensing operation is running"}
    try:
        try:
            hw = get_hardware()
            ok, message = hw.confirm_slot_recovered(slot, (note or "")[:200])
            hw_status = hw.get_status()
        except Exception:  # noqa: BLE001
            logger.exception("Slot recovery failed")
            return {"success": False, "code": "hardware_unavailable", "slot": slot,
                    "message": "Hardware is unavailable (see server log)"}
        if not ok:
            code = "hardware_unavailable" if not hw_status.get("available", False) else "not_allowed"
            return {"success": False, "code": code, "slot": slot, "message": message}
        try:
            all_ready = all(info.get("ready") for info in (hw_status.get("slots") or {}).values())
            device = (_set_device("idle", current_slot=slot, last_operation=f"Slot {slot} recovered by operator")
                      if all_ready else json_storage.update_device({"last_operation": f"Slot {slot} recovered by operator"}))
            if not all_ready:
                _publish("device_status_changed", {"device": device, "timestamp": now_cairo().isoformat()})
        except Exception:  # noqa: BLE001
            logger.exception("Could not record the slot recovery in the device state")
        _publish("device_status_changed", {"device": json_storage.get_device(), "reason": "slot_recovered",
                                           "slot": slot, "timestamp": now_cairo().isoformat()})
        return {"success": True, "code": "recovered", "slot": slot, "verified": False, "message": message,
                "note": "Operator-attested only: no encoder or sensor can confirm the mechanism position."}
    finally:
        _DISPENSE_LOCK.release()


# --------------------------------------------------------------- device status
def get_device_status() -> Dict[str, Any]:
    """Stored device state combined with live hardware info (never overstates health)."""
    device = json_storage.get_device()
    stored_status = device.get("status")
    status = stored_status
    hardware_info: Dict[str, Any]
    hardware_error: Optional[str] = None
    try:
        hardware_info = get_hardware().get_status()
        mode = hardware_info.get("mode", get_hardware_mode())
    except Exception:  # noqa: BLE001
        logger.exception("Could not read hardware status")
        hardware_info, mode, hardware_error = {}, "unknown", "Hardware status could not be read (see server log)"
        status = "offline"
    slots = hardware_info.get("slots") or {}
    if hardware_error is None:
        if not hardware_info.get("available", False):
            status = "offline"
        elif hardware_info.get("state") == "error" or hardware_info.get("error"):
            status = "error"
        elif any(not info.get("ready") for info in slots.values()):
            status = "error"  # at least one slot needs operator attention (it alone refuses to dispense)
    return {
        "status": status,
        "current_slot": device.get("current_slot"),
        "last_operation": device.get("last_operation"),
        "stored_status": stored_status,
        "operational": status in ("idle", "moving", "dispensing"),
        "hardware_mode": mode,
        "slots": slots,
        "hardware": hardware_info,
        "hardware_error": hardware_error,
    }


def recover_interrupted_operations() -> int:
    """Mark dose logs left in pending/dispensing (crash/restart) as failed.

    Medication is never re-dispensed automatically. A ``dispensing`` log means a motor may have
    been running: that medication's slot is marked position-unknown (all slots if it cannot be
    determined). Returns the number of logs fixed.
    """
    with _DISPENSE_LOCK:
        fixed = 0
        unknown_slots: set = set()
        motion_possible = False
        for log in json_storage.get_all("dose_logs"):
            status = log.get("status")
            if status not in ("pending", "dispensing"):
                continue
            json_storage.update_item("dose_logs", log["id"], {
                "status": "failed",
                "message": "Interrupted by application restart; dispensing was not verified"})
            fixed += 1
            if status == "dispensing":
                motion_possible = True
                med = json_storage.get_by_id("medications", log.get("medication_id") or "")
                slot = (med or {}).get("slot")
                if isinstance(slot, int) and slot in FIXED_SLOTS:
                    unknown_slots.add(slot)
                else:
                    unknown_slots.update(FIXED_SLOTS)
        device = json_storage.get_device()
        if device.get("status") in ("moving", "dispensing") and not motion_possible:
            motion_possible = True
            unknown_slots.update(FIXED_SLOTS)
        if motion_possible:
            try:
                hw = get_hardware()
                for slot in sorted(unknown_slots):
                    hw.mark_slot_unknown(slot, "interrupted by an application restart")
            except Exception:  # noqa: BLE001
                logger.exception("Could not mark interrupted slots position-unknown")
        if fixed or motion_possible:
            single = next(iter(unknown_slots)) if len(unknown_slots) == 1 else None
            json_storage.update_device({"status": "error", "current_slot": single,
                                        "last_operation": "Interrupted by restart; slot position(s) unknown"})
            logger.warning("Recovered %d interrupted dose log(s); affected slots: %s", fixed, sorted(unknown_slots))
        return fixed
