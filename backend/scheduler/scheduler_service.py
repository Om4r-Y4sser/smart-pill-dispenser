"""APScheduler 3.x integration (BackgroundScheduler, Africa/Cairo).

Safety design
* In-memory job store only; JSON storage is the source of truth (``reload_schedules``).
* ``misfire_grace_time=60`` + ``coalesce=True``: after a restart/overdue period the
  scheduler does NOT run old occurrences. The dispensing service also refuses
  occurrences that are overdue (``SPD_MAX_LATE_SECONDS``, default 300) and records
  them as ``missed``.
* Job id is ``schedule:<schedule_id>`` and ``replace_existing=True`` -> no duplicates.
* Each job passes the occurrence time to ``dispense_medication(schedule_id, scheduled_at)``;
  the service enforces at-most-once processing per occurrence.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, time, timedelta
from typing import Any, Dict, List, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from services import dispensing_service
from services.timeutil import CAIRO, TIMEZONE_NAME, now_cairo, parse_date, parse_hhmm
from storage import json_storage

logger = logging.getLogger(__name__)

JOB_PREFIX = "schedule:"
MISFIRE_GRACE_SECONDS = 60

_lock = threading.RLock()
_scheduler: Optional[BackgroundScheduler] = None


def job_id_for(schedule_id: str) -> str:
    """Stable job id for a schedule."""
    return f"{JOB_PREFIX}{schedule_id}"


def _get_scheduler() -> BackgroundScheduler:
    global _scheduler
    with _lock:
        if _scheduler is None:
            _scheduler = BackgroundScheduler(
                timezone=CAIRO,
                job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": MISFIRE_GRACE_SECONDS},
            )
        return _scheduler


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _schedule_problem(schedule: Any) -> Optional[str]:
    """Return a human-readable problem, or None if the schedule can be registered."""
    if not isinstance(schedule, dict):
        return "schedule must be a dict"
    if not isinstance(schedule.get("id"), str) or not schedule["id"]:
        return "schedule id missing"
    if not isinstance(schedule.get("medication_id"), str) or not schedule["medication_id"]:
        return "medication_id missing"
    try:
        parse_hhmm(schedule.get("time"))  # type: ignore[arg-type]
        start = parse_date(schedule.get("start_date"))  # type: ignore[arg-type]
        end = parse_date(schedule["end_date"]) if schedule.get("end_date") else None
    except (ValueError, TypeError) as exc:
        return f"invalid time/date: {exc}"
    days = schedule.get("days")
    if not isinstance(days, list) or not days or not all(_is_int(d) and 0 <= d <= 6 for d in days):
        return "days must be a non-empty list of integers 0-6 (0=Monday)"
    if end is not None and end < start:
        return "end_date is before start_date"
    if end is not None and end < now_cairo().date():
        return "schedule has already ended"
    if json_storage.get_by_id("medications", schedule["medication_id"]) is None:
        return "medication does not exist"
    return None


def _build_trigger(schedule: Dict[str, Any]) -> CronTrigger:
    at = parse_hhmm(schedule["time"])
    start = parse_date(schedule["start_date"])
    end = parse_date(schedule["end_date"]) if schedule.get("end_date") else None
    return CronTrigger(
        hour=at.hour,
        minute=at.minute,
        second=0,
        day_of_week=",".join(str(d) for d in sorted(set(schedule["days"]))),  # APScheduler: 0=Mon..6=Sun
        start_date=datetime.combine(start, time(0, 0), tzinfo=CAIRO),
        end_date=datetime.combine(end, time(23, 59, 59), tzinfo=CAIRO) if end else None,
        timezone=CAIRO,
    )


def _remove_job(schedule_id: str) -> bool:
    try:
        _get_scheduler().remove_job(job_id_for(schedule_id))
        return True
    except Exception:  # JobLookupError: already absent
        return False


def _current_occurrence(schedule: Dict[str, Any]) -> datetime:
    """Occurrence (Cairo-aware) this firing belongs to: the schedule time nearest to now."""
    now = now_cairo()
    candidate = datetime.combine(now.date(), parse_hhmm(schedule["time"]), tzinfo=CAIRO)
    if candidate - now > timedelta(hours=12):
        candidate -= timedelta(days=1)
    elif now - candidate > timedelta(hours=12):
        candidate += timedelta(days=1)
    return candidate


def _run_scheduled_dispense(schedule_id: str) -> None:
    """Job body. Never raises (APScheduler would only log it)."""
    try:
        schedule = json_storage.get_by_id("schedules", schedule_id)
        if schedule is None:
            logger.warning("Job fired for unknown schedule %s; removing job", schedule_id)
            _remove_job(schedule_id)
            return
        occurrence = _current_occurrence(schedule)
        result = dispensing_service.dispense_medication(schedule_id, scheduled_at=occurrence)
        log = logger.info if result.get("success") else logger.warning
        log("Scheduled dispense %s @ %s -> %s", schedule_id, occurrence.isoformat(), result.get("message"))
    except Exception:  # noqa: BLE001
        logger.exception("Scheduled dispense for %s crashed", schedule_id)


def _apply_schedule(schedule: Any) -> bool:
    """Register/replace the job for a schedule; remove it if disabled/invalid. True if active."""
    schedule_id = schedule.get("id") if isinstance(schedule, dict) else None
    if isinstance(schedule, dict) and not schedule.get("enabled", False):
        if isinstance(schedule_id, str):
            _remove_job(schedule_id)
        logger.info("Schedule %s is disabled; not registered", schedule_id)
        return False
    problem = _schedule_problem(schedule)
    if problem:
        if isinstance(schedule_id, str):
            _remove_job(schedule_id)
        logger.warning("Schedule %s not registered: %s", schedule_id, problem)
        return False
    with _lock:
        # Before start(), APScheduler queues jobs without applying replace_existing,
        # so clear any previous job(s) with this id first to guarantee no duplicates.
        while _remove_job(schedule_id):
            pass
        _get_scheduler().add_job(
            _run_scheduled_dispense,
            trigger=_build_trigger(schedule),
            args=[schedule_id],
            id=job_id_for(schedule_id),
            name=f"dispense {schedule_id}",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=MISFIRE_GRACE_SECONDS,
        )
    logger.info("Registered schedule %s", schedule_id)
    return True


def register_schedule(schedule: dict) -> bool:
    """Validate and register a schedule. Returns True if a job is now active."""
    return _apply_schedule(schedule)


def update_schedule(schedule: dict) -> bool:
    """Re-register (replace) the job for an updated schedule; removes it if now disabled/invalid."""
    return _apply_schedule(schedule)


def remove_schedule(schedule_id: str) -> None:
    """Remove the job for a schedule; no error if it does not exist."""
    if not _remove_job(schedule_id):
        logger.debug("No job to remove for schedule %s", schedule_id)


def reload_schedules() -> Dict[str, Any]:
    """Rebuild all jobs from JSON storage (source of truth).

    Returns ``{"registered": [ids], "skipped": [ids], "removed": [stale job ids]}``.
    """
    try:
        schedules = json_storage.get_all("schedules")
    except json_storage.StorageError:
        logger.exception("Cannot reload schedules: storage error")
        raise
    registered: List[str] = []
    skipped: List[str] = []
    with _lock:
        for schedule in schedules:
            sid = schedule.get("id")
            (registered if _apply_schedule(schedule) else skipped).append(sid)
        removed: List[str] = []
        for job in _get_scheduler().get_jobs():
            if job.id.startswith(JOB_PREFIX) and job.id[len(JOB_PREFIX):] not in registered:
                _get_scheduler().remove_job(job.id)
                removed.append(job.id)
    logger.info("Reloaded schedules: %d registered, %d skipped, %d stale removed",
                len(registered), len(skipped), len(removed))
    return {"registered": registered, "skipped": skipped, "removed": removed}


def start_scheduler() -> None:
    """Start the single background scheduler, recover interrupted doses, reload schedules."""
    with _lock:
        scheduler = _get_scheduler()
        if scheduler.running:
            logger.info("Scheduler already running; start ignored")
            return
        try:
            dispensing_service.recover_interrupted_operations()
        except Exception:  # noqa: BLE001
            logger.exception("Recovery of interrupted operations failed")
        scheduler.start()
        logger.info("Scheduler started (timezone %s)", TIMEZONE_NAME)
    reload_schedules()


def shutdown_scheduler() -> None:
    """Gracefully stop the scheduler (waits for a running dispense to finish)."""
    global _scheduler
    with _lock:
        scheduler, _scheduler = _scheduler, None
    if scheduler is not None and scheduler.running:
        scheduler.shutdown(wait=True)
        logger.info("Scheduler stopped")


def get_scheduler_status() -> Dict[str, Any]:
    """``{"running": bool, "timezone": str, "job_count": int, "jobs": [{"job_id", "schedule_id",
    "next_run_time" (ISO or None), "trigger"}]}``"""
    with _lock:
        scheduler = _scheduler
        jobs = scheduler.get_jobs() if scheduler is not None else []
        job_info = []
        for job in jobs:
            next_run = getattr(job, "next_run_time", None)
            job_info.append({
                "job_id": job.id,
                "schedule_id": job.id[len(JOB_PREFIX):] if job.id.startswith(JOB_PREFIX) else job.id,
                "next_run_time": next_run.isoformat() if next_run else None,
                "trigger": str(job.trigger),
            })
        return {"running": bool(scheduler is not None and scheduler.running),
                "timezone": TIMEZONE_NAME, "job_count": len(job_info), "jobs": job_info}
