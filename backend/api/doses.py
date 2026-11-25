"""Dose endpoints: ``/api/doses``.

The API never changes a dose's status itself. Confirmation and dispensing are delegated to the
core, which owns the state machine and ALWAYS reports through a ``success`` field; the API turns
that into HTTP (decision D-1) and never reports success when ``success`` is false.

Manual dispensing: ``POST /api/doses/dispense/{schedule_id}`` -> once per day per ENABLED schedule,
on a scheduled weekday within the start/end dates, for an ACTIVE medication (decision D-8).

Dispense result -> HTTP:
  success                                       -> 200
  unknown schedule / medication                 -> 404
  duplicate, missed, validation, slot_not_ready -> 409
  hardware_unavailable/failure, interrupted,
  pill_not_detected                             -> 503
"""

import logging
import threading
from datetime import date as date_type
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict

from api.common import map_service_error, scrub
from services.dispensing_service import (
    confirm_dose_taken,
    dispense_medication,
    get_device_status,
)
from storage.json_storage import get_all, get_by_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/doses", tags=["doses"])

DoseStatus = Literal["pending", "dispensing", "dispensed", "taken", "missed", "failed"]

#: One physical device => only one manual dispense at a time. Non-blocking:
#: a second request gets 409 instead of queueing behind the first.
_dispense_lock = threading.Lock()

_CONFLICT_CODES = {"duplicate", "missed", "validation", "slot_not_ready", "invalid_state"}


class DoseOut(BaseModel):
    """Dose log as stored."""

    model_config = ConfigDict(extra="allow")

    id: str
    schedule_id: str
    medication_id: str
    scheduled_at: Optional[str] = None
    dispensed_at: Optional[str] = None
    taken_at: Optional[str] = None
    status: str
    message: str = ""
    # Medication details resolved from storage (archived medications included) so history
    # does not depend on the medication appearing in the active medications list.
    medication_name: Optional[str] = None
    medication_slot: Optional[int] = None
    medication_quantity_per_dose: Optional[int] = None


def _with_medication_details(doses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return copies of ``doses`` with medication name/slot/quantity added (archived included)."""
    medications = {m.get("id"): m for m in get_all("medications")}
    enriched: List[Dict[str, Any]] = []
    for dose in doses:
        medication = medications.get(dose.get("medication_id")) or {}
        enriched.append({
            **dose,
            "medication_name": medication.get("name"),
            "medication_slot": medication.get("slot"),
            "medication_quantity_per_dose": medication.get("quantity_per_dose"),
        })
    return enriched


def _ensure_device_not_busy() -> None:
    """Refuse a manual dispense while a cycle is running or the device is offline.

    A device in ``error`` is NOT refused here: recovery is per slot and the core refuses an
    affected slot itself (with a precise message) while healthy slots stay usable.
    """
    try:
        device = get_device_status()
    except Exception:  # noqa: BLE001
        logger.exception("Could not read device status before dispensing")
        raise HTTPException(status_code=503, detail="Device status is unavailable")

    state = (device or {}).get("status")
    if state in ("moving", "dispensing"):
        raise HTTPException(status_code=409, detail=f"Device is busy ({state})")
    if state == "offline":
        raise HTTPException(status_code=503, detail="Device is offline; cannot dispense")


def _error_for_result(result: Dict[str, Any]) -> HTTPException:
    """HTTP error for an unsuccessful core result (message comes from the core, paths scrubbed)."""
    code = result.get("code")
    message = scrub(result.get("message")) or "Operation failed"
    if code == "not_found":
        return HTTPException(status_code=404, detail=message)
    if code in _CONFLICT_CODES:
        return HTTPException(status_code=409, detail=message)
    if code in ("hardware_unavailable", "hardware_failure", "interrupted", "pill_not_detected"):
        return HTTPException(status_code=503, detail=message)
    # Unknown code: fall back on whether a dose log exists (failure after dose-log creation = hardware)
    return HTTPException(status_code=503 if result.get("dose_id") else 409, detail=message)


@router.get("", response_model=List[DoseOut])
def list_doses(
    status: Optional[DoseStatus] = Query(default=None),
    medication_id: Optional[str] = Query(default=None),
    schedule_id: Optional[str] = Query(default=None),
    on_date: Optional[date_type] = Query(
        default=None, alias="date", description="YYYY-MM-DD; matches the scheduled_at date"
    ),
) -> List[Dict[str, Any]]:
    """Return dose logs, optionally filtered."""
    doses = get_all("dose_logs")
    if status is not None:
        doses = [d for d in doses if d.get("status") == status]
    if medication_id is not None:
        doses = [d for d in doses if d.get("medication_id") == medication_id]
    if schedule_id is not None:
        doses = [d for d in doses if d.get("schedule_id") == schedule_id]
    if on_date is not None:
        prefix = on_date.isoformat()
        doses = [d for d in doses if str(d.get("scheduled_at") or "")[:10] == prefix]
    return _with_medication_details(doses)


@router.get("/{dose_id}", response_model=DoseOut)
def read_dose(dose_id: str) -> Dict[str, Any]:
    """Return one dose log or 404."""
    dose = get_by_id("dose_logs", dose_id)
    if dose is None:
        raise HTTPException(status_code=404, detail="Dose not found")
    return _with_medication_details([dose])[0]


@router.post("/dispense/{schedule_id}")
def dispense_now(schedule_id: str) -> Dict[str, Any]:
    """Manually trigger the same dispensing workflow the scheduler uses (once per day per schedule)."""
    schedule = get_by_id("schedules", schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    if not schedule.get("enabled"):
        raise HTTPException(status_code=409, detail="Schedule is disabled; enable it to dispense")

    medication = get_by_id("medications", schedule.get("medication_id", ""))
    if medication is None:
        raise HTTPException(status_code=404, detail="Medication for this schedule not found")
    if not medication.get("active", True):
        raise HTTPException(status_code=409, detail="Medication is inactive; it cannot be dispensed")

    if not _dispense_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A dispensing operation is already in progress")
    try:
        _ensure_device_not_busy()
        result = dispense_medication(schedule_id)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise map_service_error(exc, "Dispensing")
    finally:
        _dispense_lock.release()

    if not result.get("success"):
        logger.warning("Manual dispense for schedule %s not successful: %s", schedule_id, result.get("code"))
        raise _error_for_result(result)

    return {
        "message": scrub(result.get("message")),
        "verified": result.get("verified"),
        "result": scrub(result),
        "dose": get_by_id("dose_logs", result.get("dose_id") or ""),
    }


@router.post("/{dose_id}/confirm")
def confirm_dose(dose_id: str) -> Dict[str, Any]:
    """Record the user's explicit confirmation that a dispensed dose was taken."""
    try:
        result = confirm_dose_taken(dose_id)
    except Exception as exc:  # noqa: BLE001
        raise map_service_error(exc, "Confirming the dose")
    if not result.get("success"):
        raise _error_for_result(result)
    return {
        "message": "Dose confirmed as taken",
        "result": result,
        "dose": get_by_id("dose_logs", dose_id),
    }
