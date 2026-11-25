"""Medication endpoints: ``/api/medications``.

# Business rules enforced here (documented in INTEGRATION_REPORT.md):
# * A physical slot may hold only one ACTIVE medication (409 on conflict).
#   Inactive medications do not occupy a slot.
# * Deactivating a medication disables and de-schedules all of its schedules.
# * A medication referenced by any schedule or dose log cannot be deleted (409);
#   deactivate it instead. This guarantees no orphaned records.
# """

# import logging
# from typing import Any, Dict, List, Optional

# from fastapi import APIRouter, HTTPException
# from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator

# from api.common import WRITE_LOCK, new_id, now_iso, resync_scheduler
# from hardware import FIXED_SLOTS
# from scheduler.scheduler_service import remove_schedule
# from storage.json_storage import (
#     create_item,
#     delete_item,
#     get_all,
#     get_by_id,
#     update_item,
# )

# logger = logging.getLogger(__name__)

# router = APIRouter(prefix="/api/medications", tags=["medications"])


# # --------------------------------------------------------------------------- models
# def _check_fixed_slot(value: Optional[int]) -> Optional[int]:
#     """The design has exactly three FIXED slots (each with its own motor)."""
#     if value is not None and value not in FIXED_SLOTS:
#         raise ValueError(f"slot must be one of the fixed slots {list(FIXED_SLOTS)}")
#     return value


# class MedicationCreate(BaseModel):
#     """Request body for creating a medication."""

#     model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

#     name: str = Field(min_length=1, max_length=100)
#     description: str = Field(default="", max_length=500)
#     slot: StrictInt = Field(gt=0)
#     quantity_per_dose: StrictInt = Field(default=1, gt=0)
#     active: StrictBool = True

#     @field_validator("slot")
#     @classmethod
#     def _slot_is_fixed(cls, value: int) -> int:
#         return _check_fixed_slot(value)  # type: ignore[return-value]


# class MedicationUpdate(BaseModel):
#     """Request body for updating a medication. Only supplied fields change."""

#     model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

#     name: Optional[str] = Field(default=None, min_length=1, max_length=100)
#     description: Optional[str] = Field(default=None, max_length=500)
#     slot: Optional[StrictInt] = Field(default=None, gt=0)
#     quantity_per_dose: Optional[StrictInt] = Field(default=None, gt=0)
#     active: Optional[StrictBool] = None

#     @field_validator("slot")
#     @classmethod
#     def _slot_is_fixed(cls, value: Optional[int]) -> Optional[int]:
#         return _check_fixed_slot(value)

#     @model_validator(mode="after")
#     def _check_provided_fields(self) -> "MedicationUpdate":
#         if not self.model_fields_set:
#             raise ValueError("At least one field must be provided")
#         for field_name in self.model_fields_set:
#             if getattr(self, field_name) is None:
#                 raise ValueError(f"{field_name} must not be null")
#         return self


# class MedicationOut(BaseModel):
#     """Medication as stored."""

#     model_config = ConfigDict(extra="allow")

#     id: str
#     name: str
#     description: str = ""
#     slot: int
#     quantity_per_dose: int
#     active: bool
#     created_at: str


# class MedicationUpdateOut(MedicationOut):
#     """Updated medication plus the schedules that were disabled as a side effect."""

#     disabled_schedule_ids: List[str] = Field(default_factory=list)


# # --------------------------------------------------------------------------- helpers
# def _find_slot_conflict(slot: int, exclude_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
#     """Return the active medication occupying ``slot`` (other than ``exclude_id``), if any."""
#     for medication in get_all("medications"):
#         if (
#             medication.get("active", True)
#             and medication.get("slot") == slot
#             and medication.get("id") != exclude_id
#         ):
#             return medication
#     return None


# def _raise_slot_conflict(slot: int, holder: Dict[str, Any]) -> None:
#     raise HTTPException(
#         status_code=409,
#         detail=f"Slot {slot} is already assigned to active medication '{holder.get('name')}'",
#     )


# def _disable_dependent_schedules(medication_id: str) -> List[str]:
#     """Remove from the scheduler and disable every enabled schedule of the medication."""
#     disabled: List[str] = []
#     try:
#         for schedule in get_all("schedules"):
#             if schedule.get("medication_id") == medication_id and schedule.get("enabled"):
#                 remove_schedule(schedule["id"])
#                 update_item("schedules", schedule["id"], {"enabled": False})
#                 disabled.append(schedule["id"])
#     except Exception:  # noqa: BLE001
#         logger.exception("Failed to disable schedules of medication %s", medication_id)
#         resync_scheduler()
#         raise HTTPException(
#             status_code=500,
#             detail=(
#                 "Failed to disable this medication's schedules. The medication was not "
#                 "changed; please review its schedules."
#             ),
#         )
#     return disabled


# # --------------------------------------------------------------------------- endpoints
# @router.get("", response_model=List[MedicationOut])
# def list_medications() -> List[Dict[str, Any]]:
#     """Return all medications."""
#     return get_all("medications")


# @router.get("/{medication_id}", response_model=MedicationOut)
# def read_medication(medication_id: str) -> Dict[str, Any]:
#     """Return one medication or 404."""
#     medication = get_by_id("medications", medication_id)
#     if medication is None:
#         raise HTTPException(status_code=404, detail="Medication not found")
#     return medication


# @router.post("", response_model=MedicationOut, status_code=201)
# def create_medication(payload: MedicationCreate) -> Dict[str, Any]:
#     """Create a medication."""
#     with WRITE_LOCK:
#         if payload.active:
#             holder = _find_slot_conflict(payload.slot)
#             if holder is not None:
#                 _raise_slot_conflict(payload.slot, holder)

#         item = {
#             "id": new_id(),
#             "name": payload.name,
#             "description": payload.description,
#             "slot": payload.slot,
#             "quantity_per_dose": payload.quantity_per_dose,
#             "active": payload.active,
#             "created_at": now_iso(),
#         }
#         created = create_item("medications", item)
#     logger.info("Created medication %s", item["id"])
#     return created


# @router.put("/{medication_id}", response_model=MedicationUpdateOut)
# def update_medication(medication_id: str, payload: MedicationUpdate) -> Dict[str, Any]:
#     """Update supplied fields of a medication.

#     Deactivating (``active: false``) first disables and de-schedules all of the
#     medication's enabled schedules, then saves the medication.
#     """
#     updates = payload.model_dump(exclude_unset=True)

#     with WRITE_LOCK:
#         existing = get_by_id("medications", medication_id)
#         if existing is None:
#             raise HTTPException(status_code=404, detail="Medication not found")

#         was_active = existing.get("active", True)
#         will_be_active = updates.get("active", was_active)

#         occupies_slot_now = will_be_active and (
#             "slot" in updates or (not was_active and will_be_active)
#         )
#         if occupies_slot_now:
#             slot = updates.get("slot", existing.get("slot"))
#             holder = _find_slot_conflict(slot, exclude_id=medication_id)
#             if holder is not None:
#                 _raise_slot_conflict(slot, holder)

#         disabled_ids: List[str] = []
#         if was_active and updates.get("active") is False:
#             disabled_ids = _disable_dependent_schedules(medication_id)

#         updated = update_item("medications", medication_id, updates)
#         if updated is None:
#             raise HTTPException(status_code=404, detail="Medication not found")

#     logger.info("Updated medication %s (disabled %d schedules)", medication_id, len(disabled_ids))
#     return {**updated, "disabled_schedule_ids": disabled_ids}


# @router.delete("/{medication_id}")
# def delete_medication(medication_id: str) -> Dict[str, Any]:
#     """Delete a medication that nothing depends on; otherwise 409."""
#     with WRITE_LOCK:
#         if get_by_id("medications", medication_id) is None:
#             raise HTTPException(status_code=404, detail="Medication not found")

#         schedule_count = sum(
#             1 for s in get_all("schedules") if s.get("medication_id") == medication_id
#         )
#         dose_count = sum(
#             1 for d in get_all("dose_logs") if d.get("medication_id") == medication_id
#         )
#         if schedule_count or dose_count:
#             raise HTTPException(
#                 status_code=409,
#                 detail=(
#                     f"Cannot delete medication: {schedule_count} schedule(s) and "
#                     f"{dose_count} dose log(s) reference it. Delete its schedules, or set "
#                     "active to false to keep the history."
#                 ),
#             )

#         if not delete_item("medications", medication_id):
#             raise HTTPException(status_code=404, detail="Medication not found")

#     logger.info("Deleted medication %s", medication_id)
#     return {"message": "Medication deleted", "id": medication_id}

"""Medication endpoints: ``/api/medications``.

Business rules enforced here (documented in INTEGRATION_REPORT.md):
* A physical slot may hold only one ACTIVE medication (409 on conflict).
  Inactive medications do not occupy a slot.
* Deactivating a medication disables and de-schedules all of its schedules.
* A medication referenced by any schedule or dose log cannot be deleted (409);
  deactivate it instead. This guarantees no orphaned records.
"""

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator

from api.common import WRITE_LOCK, new_id, now_iso, resync_scheduler
from hardware import FIXED_SLOTS
from scheduler.scheduler_service import remove_schedule
from storage.json_storage import (
    create_item,
    delete_item,
    get_all,
    get_by_id,
    update_item,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/medications", tags=["medications"])


# --------------------------------------------------------------------------- models
def _check_fixed_slot(value: Optional[int]) -> Optional[int]:
    """The design has exactly three FIXED slots (each with its own motor)."""
    if value is not None and value not in FIXED_SLOTS:
        raise ValueError(f"slot must be one of the fixed slots {list(FIXED_SLOTS)}")
    return value


class MedicationCreate(BaseModel):
    """Request body for creating a medication."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    slot: StrictInt = Field(gt=0)
    quantity_per_dose: StrictInt = Field(default=1, gt=0)
    active: StrictBool = True

    @field_validator("slot")
    @classmethod
    def _slot_is_fixed(cls, value: int) -> int:
        return _check_fixed_slot(value)  # type: ignore[return-value]


class MedicationReplacement(BaseModel):
    """Details for a replacement medication; it inherits the old medication's slot."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    quantity_per_dose: StrictInt = Field(default=1, gt=0)



class MedicationUpdate(BaseModel):
    """Request body for updating a medication. Only supplied fields change."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=500)
    slot: Optional[StrictInt] = Field(default=None, gt=0)
    quantity_per_dose: Optional[StrictInt] = Field(default=None, gt=0)
    active: Optional[StrictBool] = None

    @field_validator("slot")
    @classmethod
    def _slot_is_fixed(cls, value: Optional[int]) -> Optional[int]:
        return _check_fixed_slot(value)

    @model_validator(mode="after")
    def _check_provided_fields(self) -> "MedicationUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided")
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(f"{field_name} must not be null")
        return self


class MedicationOut(BaseModel):
    """Medication as stored."""

    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    description: str = ""
    slot: int
    quantity_per_dose: int
    active: bool
    created_at: str


class MedicationUpdateOut(MedicationOut):
    """Updated medication plus the schedules that were disabled as a side effect."""

    disabled_schedule_ids: List[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- helpers
def _find_slot_conflict(slot: int, exclude_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Return the active medication occupying ``slot`` (other than ``exclude_id``), if any."""
    for medication in get_all("medications"):
        if (
            medication.get("active", True)
            and medication.get("slot") == slot
            and medication.get("id") != exclude_id
        ):
            return medication
    return None


def _raise_slot_conflict(slot: int, holder: Dict[str, Any]) -> None:
    raise HTTPException(
        status_code=409,
        detail=f"Slot {slot} is already assigned to active medication '{holder.get('name')}'",
    )


def _disable_dependent_schedules(medication_id: str) -> List[str]:
    """Remove from the scheduler and disable every enabled schedule of the medication."""
    disabled: List[str] = []
    try:
        for schedule in get_all("schedules"):
            if schedule.get("medication_id") == medication_id and schedule.get("enabled"):
                remove_schedule(schedule["id"])
                update_item("schedules", schedule["id"], {"enabled": False})
                disabled.append(schedule["id"])
    except Exception:  # noqa: BLE001
        logger.exception("Failed to disable schedules of medication %s", medication_id)
        resync_scheduler()
        raise HTTPException(
            status_code=500,
            detail=(
                "Failed to disable this medication's schedules. The medication was not "
                "changed; please review its schedules."
            ),
        )
    return disabled


# --------------------------------------------------------------------------- endpoints
@router.get("", response_model=List[MedicationOut])
def list_medications() -> List[Dict[str, Any]]:
    """Return medications that have not been archived."""
    return [
        medication
        for medication in get_all("medications")
        if not medication.get("archived", False)
    ]


@router.get("/{medication_id}", response_model=MedicationOut)
def read_medication(medication_id: str) -> Dict[str, Any]:
    """Return one medication or 404."""
    medication = get_by_id("medications", medication_id)
    if medication is None:
        raise HTTPException(status_code=404, detail="Medication not found")
    return medication


@router.post("", response_model=MedicationOut, status_code=201)
def create_medication(payload: MedicationCreate) -> Dict[str, Any]:
    """Create a medication."""
    with WRITE_LOCK:
        if payload.active:
            holder = _find_slot_conflict(payload.slot)
            if holder is not None:
                _raise_slot_conflict(payload.slot, holder)

        item = {
            "id": new_id(),
            "name": payload.name,
            "description": payload.description,
            "slot": payload.slot,
            "quantity_per_dose": payload.quantity_per_dose,
            "active": payload.active,
            "created_at": now_iso(),
        }
        created = create_item("medications", item)
    logger.info("Created medication %s", item["id"])
    return created


@router.put("/{medication_id}", response_model=MedicationUpdateOut)
def update_medication(medication_id: str, payload: MedicationUpdate) -> Dict[str, Any]:
    """Update supplied fields of a medication.

    Deactivating (``active: false``) first disables and de-schedules all of the
    medication's enabled schedules, then saves the medication.
    """
    updates = payload.model_dump(exclude_unset=True)

    with WRITE_LOCK:
        existing = get_by_id("medications", medication_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Medication not found")

        was_active = existing.get("active", True)
        will_be_active = updates.get("active", was_active)

        occupies_slot_now = will_be_active and (
            "slot" in updates or (not was_active and will_be_active)
        )
        if occupies_slot_now:
            slot = updates.get("slot", existing.get("slot"))
            holder = _find_slot_conflict(slot, exclude_id=medication_id)
            if holder is not None:
                _raise_slot_conflict(slot, holder)

        disabled_ids: List[str] = []
        if was_active and updates.get("active") is False:
            disabled_ids = _disable_dependent_schedules(medication_id)

        updated = update_item("medications", medication_id, updates)
        if updated is None:
            raise HTTPException(status_code=404, detail="Medication not found")

    logger.info("Updated medication %s (disabled %d schedules)", medication_id, len(disabled_ids))
    return {**updated, "disabled_schedule_ids": disabled_ids}


@router.post("/{medication_id}/replace", status_code=201)
def replace_medication(
    medication_id: str, payload: MedicationReplacement
) -> Dict[str, Any]:
    """Retire a medication and create its replacement in the same physical slot.

    Historical dose logs and old schedules remain linked to the old medication.
    Enabled old schedules are removed from the scheduler and disabled before the
    replacement is activated.
    """
    with WRITE_LOCK:
        old = get_by_id("medications", medication_id)
        if old is None:
            raise HTTPException(status_code=404, detail="Medication not found")

        slot = old.get("slot")
        if slot not in FIXED_SLOTS:
            raise HTTPException(
                status_code=409,
                detail="The old medication has an invalid slot; cannot replace it safely.",
            )

        # Check that no other active medication is already using this physical slot.
        holder = _find_slot_conflict(slot, exclude_id=medication_id)
        if holder is not None:
            _raise_slot_conflict(slot, holder)

        # Create the replacement inactive first. This avoids temporarily having
        # two active medications assigned to the same physical slot.
        replacement_item = {
            "id": new_id(),
            "name": payload.name,
            "description": payload.description,
            "slot": slot,
            "quantity_per_dose": payload.quantity_per_dose,
            "active": False,
            "created_at": now_iso(),
        }
        created = create_item("medications", replacement_item)

        try:
            disabled_ids = _disable_dependent_schedules(medication_id)
            retired = update_item("medications", medication_id, {"active": False})
            if retired is None:
                raise RuntimeError("Could not deactivate the old medication")

            activated = update_item("medications", created["id"], {"active": True})
            if activated is None:
                raise RuntimeError("Could not activate the replacement medication")
        except HTTPException:
            # Do not leave an unused replacement record if the old medication
            # could not be safely retired.
            delete_item("medications", created["id"])
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("Medication replacement failed for %s", medication_id)
            # Leave the replacement inactive if any step failed. This is safer
            # than allowing two active medications to occupy the same slot.
            try:
                update_item("medications", created["id"], {"active": False})
                resync_scheduler()
            except Exception:  # noqa: BLE001
                logger.exception("Could not restore scheduler after replacement failure")
            raise HTTPException(
                status_code=500,
                detail=(
                    "Replacement did not finish completely. Check both medication "
                    "records and schedules before retrying."
                ),
            ) from exc

    logger.info(
        "Replaced medication %s with %s in slot %s",
        medication_id,
        created["id"],
        slot,
    )
    return {
        "message": "Medication replaced. Old dose history was preserved.",
        "old_medication": retired,
        "new_medication": activated,
        "disabled_schedule_ids": disabled_ids,
    }



@router.delete("/{medication_id}")
def delete_medication(medication_id: str) -> Dict[str, Any]:
    """Remove a medication from the active list without orphaning history.

    If schedules or dose logs reference this medication, archive it instead of
    physically deleting its record. This preserves medication_id references
    used by historical dose logs and schedules.
    """
    with WRITE_LOCK:
        medication = get_by_id("medications", medication_id)
        if medication is None:
            raise HTTPException(status_code=404, detail="Medication not found")

        schedule_count = sum(
            1 for s in get_all("schedules") if s.get("medication_id") == medication_id
        )
        dose_count = sum(
            1 for d in get_all("dose_logs") if d.get("medication_id") == medication_id
        )

        if schedule_count or dose_count:
            # Stop future dispensing and retain the medication record for history.
            _disable_dependent_schedules(medication_id)
            archived = update_item(
                "medications",
                medication_id,
                {"active": False, "archived": True},
            )
            if archived is None:
                raise HTTPException(status_code=404, detail="Medication not found")

            logger.info(
                "Archived medication %s (preserved %d schedules and %d dose logs)",
                medication_id,
                schedule_count,
                dose_count,
            )
            return {
                "message": "Medication removed from the list; history preserved.",
                "id": medication_id,
                "archived": True,
                "preserved_schedule_count": schedule_count,
                "preserved_dose_log_count": dose_count,
            }

        if not delete_item("medications", medication_id):
            raise HTTPException(status_code=404, detail="Medication not found")

    logger.info("Deleted medication %s", medication_id)
    return {"message": "Medication deleted", "id": medication_id, "archived": False}
