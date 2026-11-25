"""Device endpoints: ``/api/device``.

The API never touches hardware: stop and recovery go through the core's service functions.
Everything returned is scrubbed of file-system paths.
"""

import logging
from typing import Any, Dict

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from api.common import scrub
from scheduler.scheduler_service import get_scheduler_status
from services.dispensing_service import emergency_stop as core_emergency_stop
from services.dispensing_service import get_device_status, recover_slot

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/device", tags=["device"])

#: Device states in which the device reports itself able to work.
AVAILABLE_STATES = ("idle", "moving", "dispensing")


class SlotRecoveryRequest(BaseModel):
    """Operator attestation that one slot's mechanism is at its rest position."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    confirm_aligned: StrictBool = Field(
        description="Must be true: you physically checked/aligned this slot's mechanism."
    )
    note: str = Field(default="", max_length=200)


@router.get("/status")
def device_status() -> Dict[str, Any]:
    """Return the device state (including per-slot readiness) reported by the core."""
    try:
        return scrub(get_device_status())
    except Exception:  # noqa: BLE001
        logger.exception("get_device_status failed")
        raise HTTPException(status_code=503, detail="Device status is unavailable")


@router.get("/scheduler")
def scheduler_status() -> Dict[str, Any]:
    """Return scheduler state and job information."""
    try:
        return get_scheduler_status()
    except Exception:  # noqa: BLE001
        logger.exception("get_scheduler_status failed")
        raise HTTPException(status_code=503, detail="Scheduler status is unavailable")


@router.get("/health")
def device_health() -> Dict[str, Any]:
    """Lightweight health check.

    ``backend`` is always ``running`` if this responds. ``device_available`` reflects only what the
    core reports; the mode comes from the core (never from a second configuration source) and the
    note says what is NOT known: hardware is open-loop and unverified.
    """
    state = None
    mode = "unknown"
    slots: Dict[str, Any] = {}
    try:
        device = get_device_status() or {}
        state = device.get("status")
        mode = device.get("hardware_mode", "unknown")
        slots = {str(k): bool(v.get("ready")) for k, v in (device.get("slots") or {}).items()}
    except Exception:  # noqa: BLE001
        logger.exception("Health check could not read device status")

    available = state in AVAILABLE_STATES
    if mode == "mock":
        note = "Mock hardware mode: no physical device is being controlled."
    elif state is None:
        note = "Device status could not be read."
    else:
        note = ("Availability is as reported by the core. Motors are open-loop (no encoders) and no pill "
                "sensor is assumed: hardware operation is not independently verified.")

    return {
        "backend": "running",
        "status": "ok" if available else "degraded",
        "device_available": available,
        "device_status": state or "unknown",
        "hardware_mode": mode,
        "slots_ready": slots,
        "note": note,
    }


@router.post("/emergency-stop")
def emergency_stop() -> Dict[str, Any]:
    """Stop all slot motors via the core. Software stop only - NOT a certified/safety-rated stop.

    The interrupted slot (if any) becomes position-unknown and must be recovered individually.
    """
    try:
        result = core_emergency_stop()
    except Exception:  # noqa: BLE001
        logger.exception("emergency_stop failed")
        raise HTTPException(status_code=503, detail="The stop command could not be confirmed; use the physical power switch")
    if not result.get("success"):
        raise HTTPException(status_code=503, detail=scrub(result.get("message")))
    return scrub(result)


@router.post("/slots/{slot}/recover")
def recover_slot_endpoint(slot: int, payload: SlotRecoveryRequest) -> Dict[str, Any]:
    """Mark ONE slot ready again after the operator checked/aligned its mechanism (not sensor-verified)."""
    if payload.confirm_aligned is not True:
        raise HTTPException(status_code=422, detail="confirm_aligned must be true")
    try:
        result = recover_slot(slot, payload.confirm_aligned, payload.note)
    except Exception:  # noqa: BLE001
        logger.exception("recover_slot failed")
        raise HTTPException(status_code=503, detail="Slot recovery failed due to an internal error")
    if result.get("success"):
        return scrub(result)
    code = result.get("code")
    status = {"invalid_slot": 404, "hardware_unavailable": 503}.get(code, 409)
    raise HTTPException(status_code=status, detail=scrub(result.get("message")))
