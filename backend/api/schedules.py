"""Schedule endpoints: ``/api/schedules``.

Storage is the source of truth; the scheduler is kept in sync using only the
agreed scheduler contract. If scheduler synchronisation fails, the storage
change is rolled back (or the scheduler is re-synced from storage) and a 500 is
returned, so success is never reported for a failed operation.
"""

import logging
from datetime import date
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from api.common import WRITE_LOCK, new_id, resync_scheduler
from scheduler.scheduler_service import (
    register_schedule,
    remove_schedule,
    update_schedule,
)
from services.timeutil import now_cairo
from storage.json_storage import create_item, delete_item, get_all, get_by_id, update_item

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/schedules", tags=["schedules"])

TIME_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"


# --------------------------------------------------------------------------- models
def _validate_days(days: List[int]) -> List[int]:
    if not days:
        raise ValueError("days must contain at least one weekday")
    invalid = [d for d in days if d < 0 or d > 6]
    if invalid:
        raise ValueError(f"days must be integers from 0 (Monday) to 6 (Sunday); invalid: {invalid}")
    if len(set(days)) != len(days):
        raise ValueError("days must not contain duplicate weekdays")
    return sorted(days)


class ScheduleCreate(BaseModel):
    """Request body for creating a schedule."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    medication_id: str = Field(min_length=1)
    time: str = Field(pattern=TIME_PATTERN, description="HH:MM, 24-hour")
    days: List[StrictInt]
    start_date: date
    end_date: Optional[date] = None
    enabled: StrictBool = True

    @field_validator("days")
    @classmethod
    def _days_valid(cls, value: List[int]) -> List[int]:
        return _validate_days(value)

    @model_validator(mode="after")
    def _dates_valid(self) -> "ScheduleCreate":
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("end_date must not be earlier than start_date")
        return self


class ScheduleUpdate(BaseModel):
    """Request body for updating a schedule. Only supplied fields change.

    ``end_date`` may be set to ``null`` to remove the end date.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    medication_id: Optional[str] = Field(default=None, min_length=1)
    time: Optional[str] = Field(default=None, pattern=TIME_PATTERN)
    days: Optional[List[StrictInt]] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    enabled: Optional[StrictBool] = None

    @field_validator("days")
    @classmethod
    def _days_valid(cls, value: Optional[List[int]]) -> Optional[List[int]]:
        return None if value is None else _validate_days(value)

    @model_validator(mode="after")
    def _check_provided_fields(self) -> "ScheduleUpdate":
        provided = self.model_fields_set
        if not provided:
            raise ValueError("At least one field must be provided")
        for field_name in provided - {"end_date"}:
            if getattr(self, field_name) is None:
                raise ValueError(f"{field_name} must not be null")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date must not be earlier than start_date")
        return self


class ScheduleOut(BaseModel):
    """Schedule as stored."""

    model_config = ConfigDict(extra="allow")

    id: str
    medication_id: str
    time: str
    days: List[int]
    start_date: str
    end_date: Optional[str] = None
    enabled: bool


# --------------------------------------------------------------------------- helpers
def _require_medication(medication_id: str) -> Dict[str, Any]:
    medication = get_by_id("medications", medication_id)
    if medication is None:
        raise HTTPException(status_code=404, detail="Medication not found")
    return medication


def _require_active_medication_if_enabled(medication_id: str, enabled: bool) -> None:
    """Validate the medication exists; an enabled schedule needs an active medication."""
    medication = _require_medication(medication_id)
    if enabled and not medication.get("active", True):
        raise HTTPException(
            status_code=409,
            detail="Medication is inactive; activate it before enabling a schedule for it",
        )


def _reject_ended_if_enabled(end_date: Optional[str], enabled: bool) -> None:
    """Decision D-5: an ENABLED schedule whose end_date is already in the past is rejected (422)."""
    if enabled and end_date and date.fromisoformat(end_date) < now_cairo().date():
        raise HTTPException(
            status_code=422,
            detail="An enabled schedule cannot have an end_date in the past; change the end_date or disable it",
        )


def _rollback_create(schedule_id: str) -> bool:
    """Undo a failed create. Returns True when the stored record was removed."""
    try:
        remove_schedule(schedule_id)  # in case registration partially succeeded
    except Exception as exc:  # noqa: BLE001
        logger.warning("Cleanup remove_schedule(%s) failed: %s", schedule_id, type(exc).__name__)
    try:
        return bool(delete_item("schedules", schedule_id))
    except Exception:  # noqa: BLE001
        logger.critical("Could not delete schedule %s during rollback", schedule_id, exc_info=True)
        return False


def _apply_update(existing: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    """Persist ``updates`` and synchronise the scheduler; roll back on scheduler failure."""
    schedule_id = existing["id"]
    original = {key: existing.get(key) for key in updates}

    updated = update_item("schedules", schedule_id, updates)
    if updated is None:
        raise HTTPException(status_code=404, detail="Schedule not found")

    was_enabled = bool(existing.get("enabled"))
    now_enabled = bool(updated.get("enabled"))
    try:
        activated = True
        if now_enabled and was_enabled:
            activated = update_schedule(updated)
        elif now_enabled:
            activated = register_schedule(updated)
        elif was_enabled:
            remove_schedule(schedule_id)
        if now_enabled and activated is False:  # the scheduler refused: no job exists for an "enabled" schedule
            raise RuntimeError("the scheduler did not activate the schedule")
    except Exception:  # noqa: BLE001
        logger.exception("Scheduler sync failed for schedule %s; rolling back", schedule_id)
        try:
            update_item("schedules", schedule_id, original)
        except Exception:  # noqa: BLE001
            logger.critical("Rollback of schedule %s failed", schedule_id, exc_info=True)
        resync_scheduler()
        raise HTTPException(
            status_code=500,
            detail="The scheduler could not be updated; the change was rolled back.",
        )
    return updated


# --------------------------------------------------------------------------- endpoints
@router.get("", response_model=List[ScheduleOut])
def list_schedules() -> List[Dict[str, Any]]:
    """Return schedules, excluding those of archived (inactive) or missing medications.

    Excluded schedules stay in storage; disabled schedules of ACTIVE medications are still returned.
    """
    active_ids = {m.get("id") for m in get_all("medications") if m.get("active", True)}
    return [s for s in get_all("schedules") if s.get("medication_id") in active_ids]


@router.get("/{schedule_id}", response_model=ScheduleOut)
def read_schedule(schedule_id: str) -> Dict[str, Any]:
    """Return one schedule or 404."""
    schedule = get_by_id("schedules", schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return schedule


@router.post("", response_model=ScheduleOut, status_code=201)
def create_schedule(payload: ScheduleCreate) -> Dict[str, Any]:
    """Create a schedule and, if enabled, register it with the scheduler."""
    with WRITE_LOCK:
        _require_active_medication_if_enabled(payload.medication_id, payload.enabled)
        _reject_ended_if_enabled(payload.end_date.isoformat() if payload.end_date else None, payload.enabled)

        item = {
            "id": new_id(),
            "medication_id": payload.medication_id,
            "time": payload.time,
            "days": payload.days,
            "start_date": payload.start_date.isoformat(),
            "end_date": payload.end_date.isoformat() if payload.end_date else None,
            "enabled": payload.enabled,
        }
        created = create_item("schedules", item)

        if created.get("enabled"):
            try:
                if register_schedule(created) is False:
                    raise RuntimeError("the scheduler did not activate the schedule")
            except Exception:  # noqa: BLE001
                logger.exception("Scheduler registration failed for schedule %s", item["id"])
                removed = _rollback_create(item["id"])
                detail = "The schedule could not be registered with the scheduler"
                detail += (
                    "; it was not saved."
                    if removed
                    else "; the record may still exist in storage - check GET /api/schedules."
                )
                raise HTTPException(status_code=500, detail=detail)

    logger.info("Created schedule %s", item["id"])
    return created


@router.put("/{schedule_id}", response_model=ScheduleOut)
def modify_schedule(schedule_id: str, payload: ScheduleUpdate) -> Dict[str, Any]:
    """Update supplied fields of a schedule and synchronise the scheduler."""
    updates = payload.model_dump(exclude_unset=True)
    for key in ("start_date", "end_date"):
        if updates.get(key) is not None:
            updates[key] = updates[key].isoformat()

    with WRITE_LOCK:
        existing = get_by_id("schedules", schedule_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Schedule not found")

        merged = {**existing, **updates}
        end = merged.get("end_date")
        if end and date.fromisoformat(end) < date.fromisoformat(merged["start_date"]):
            raise HTTPException(status_code=422, detail="end_date must not be earlier than start_date")

        _require_active_medication_if_enabled(merged["medication_id"], bool(merged.get("enabled")))
        _reject_ended_if_enabled(merged.get("end_date"), bool(merged.get("enabled")))
        updated = _apply_update(existing, updates)

    logger.info("Updated schedule %s", schedule_id)
    return updated


@router.patch("/{schedule_id}/toggle", response_model=ScheduleOut)
def toggle_schedule(
    schedule_id: str,
    enabled: Optional[bool] = Query(
        default=None, description="Set explicitly; omit to flip the current value"
    ),
) -> Dict[str, Any]:
    """Enable/disable a schedule (flip, or set via ``?enabled=true|false``)."""
    with WRITE_LOCK:
        existing = get_by_id("schedules", schedule_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Schedule not found")

        current = bool(existing.get("enabled"))
        target = (not current) if enabled is None else enabled
        _require_active_medication_if_enabled(existing["medication_id"], target)
        _reject_ended_if_enabled(existing.get("end_date"), target)
        if target == current:
            return existing
        updated = _apply_update(existing, {"enabled": target})

    logger.info("Schedule %s enabled=%s", schedule_id, target)
    return updated


@router.delete("/{schedule_id}")
def delete_schedule(schedule_id: str) -> Dict[str, Any]:
    """Remove the scheduler job and delete the schedule. Dose logs are kept."""
    with WRITE_LOCK:
        existing = get_by_id("schedules", schedule_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Schedule not found")

        was_enabled = bool(existing.get("enabled"))
        if was_enabled:
            try:
                remove_schedule(schedule_id)
            except Exception:  # noqa: BLE001
                logger.exception("remove_schedule failed for %s", schedule_id)
                raise HTTPException(
                    status_code=500,
                    detail="Could not remove the schedule from the scheduler; nothing was deleted.",
                )

        try:
            deleted = delete_item("schedules", schedule_id)
        except Exception:  # noqa: BLE001
            logger.exception("Storage delete failed for schedule %s", schedule_id)
            if was_enabled:
                resync_scheduler()
            raise HTTPException(status_code=500, detail="The schedule could not be deleted.")
        if not deleted:
            raise HTTPException(status_code=404, detail="Schedule not found")

    logger.info("Deleted schedule %s", schedule_id)
    return {"message": "Schedule deleted", "id": schedule_id}
