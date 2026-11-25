"""API-layer tests for the Smart Pill Dispenser backend, run against the REAL core modules.

What is real here:   storage (``storage.json_storage`` on a temporary file), scheduler (a real
                     APScheduler started by the app lifespan), dispensing service, event bridge,
                     WebSocket manager, FastAPI app.
What is simulated:   hardware only - ``MockHardware`` (three independent simulated slot motors) is
                     injected into the core. No GPIO, no physical motor, no real medication.
What the spy does:   ``SchedulerSpy`` wraps the scheduler functions the API calls, only to RECORD the
                     calls and to inject failures; every call still reaches the real scheduler.

Run (from the project root):   pytest backend/tests/test_api.py
"""

import asyncio
import copy
import sys
import threading
import uuid
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Set, Tuple

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import events  # noqa: E402
import hardware  # noqa: E402
import main as app_main  # noqa: E402
import ws_manager  # noqa: E402
from api import common, device, doses, medications, schedules  # noqa: E402
from config import ConfigError, Settings, get_settings  # noqa: E402
from hardware.mock_hardware import MockHardware  # noqa: E402
from hardware.motor_controller import MotorController  # noqa: E402
from scheduler import scheduler_service  # noqa: E402
from services import dispensing_service  # noqa: E402
from services.timeutil import now_cairo  # noqa: E402
from storage import json_storage  # noqa: E402
from ws_manager import ConnectionManager  # noqa: E402

ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]


def today():
    return now_cairo().date()


def safe_time(offset_hours: int = 6) -> str:
    """A schedule time far from 'now' so a real cron job can never fire during a test."""
    return (now_cairo() + timedelta(hours=offset_hours)).strftime("%H:%M")


# --------------------------------------------------------------------------- test helpers
class SchedulerSpy:
    """Records the scheduler calls made by the API; can inject exceptions or ``False`` returns."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, Any]] = []
        self.fail_on: Set[str] = set()
        self.return_false: Set[str] = set()

    def names(self) -> List[str]:
        return [name for name, _ in self.calls]

    def wrap(self, name: str, real: Any) -> Any:
        def wrapper(*args: Any) -> Any:
            self.calls.append((name, copy.deepcopy(args[0]) if args else None))
            if name in self.fail_on:
                raise RuntimeError("boom: /secret/internal/path")
            if name in self.return_false:
                return False
            return real(*args)
        return wrapper


class StorageView:
    """Thin view on the REAL storage module (for readable assertions)."""

    @property
    def data(self) -> Dict[str, Any]:
        return json_storage.load_data()

    def get_by_id(self, collection: str, item_id: str) -> Optional[dict]:
        return json_storage.get_by_id(collection, item_id)

    def create_item(self, collection: str, item: dict) -> dict:
        return json_storage.create_item(collection, item)

    def update_item(self, collection: str, item_id: str, updates: dict) -> Optional[dict]:
        return json_storage.update_item(collection, item_id, updates)


def job_ids() -> Set[str]:
    return {job["schedule_id"] for job in scheduler_service.get_scheduler_status()["jobs"]}


def use_hardware(hw: Any) -> Any:
    hardware.set_hardware(hw)
    return hw


# --------------------------------------------------------------------------- fixtures
@pytest.fixture
def backend(monkeypatch, tmp_path):
    """Real storage (temp file) + real scheduler + MockHardware, with a recording scheduler spy."""
    scheduler_service.shutdown_scheduler()
    events.clear_event_callbacks()
    json_storage.set_data_path(tmp_path / "data.json")
    hw = use_hardware(MockHardware())
    spy = SchedulerSpy()
    for name in ("register_schedule", "update_schedule", "remove_schedule", "reload_schedules",
                 "get_scheduler_status"):
        wrapper = spy.wrap(name, getattr(scheduler_service, name))
        for module in (medications, schedules, device, common):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, wrapper)

    yield SimpleNamespace(storage=StorageView(), scheduler=spy, hw=hw, tmp=tmp_path)

    scheduler_service.shutdown_scheduler()
    hardware.reset_hardware()
    dispensing_service.set_event_publisher(None)
    events.clear_event_callbacks()
    ws_manager.manager.set_loop(None)
    json_storage.reset_data_path()


@pytest.fixture
def test_settings(tmp_path):
    return replace(get_settings(), frontend_dist_dir=tmp_path / "no-frontend")


@pytest.fixture
def client(backend, test_settings):
    with TestClient(app_main.create_app(test_settings)) as test_client:
        yield test_client


def add_medication(client: TestClient, **overrides: Any) -> Dict[str, Any]:
    body = {"name": "Medicine A", "description": "Daily", "slot": 1,
            "quantity_per_dose": 1, "active": True}
    body.update(overrides)
    response = client.post("/api/medications", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def schedule_body(medication_id: str, **overrides: Any) -> Dict[str, Any]:
    body = {"medication_id": medication_id, "time": safe_time(), "days": list(ALL_DAYS),
            "start_date": (today() - timedelta(days=1)).isoformat(), "end_date": None, "enabled": True}
    body.update(overrides)
    return body


def add_schedule(client: TestClient, medication_id: str, **overrides: Any) -> Dict[str, Any]:
    response = client.post("/api/schedules", json=schedule_body(medication_id, **overrides))
    assert response.status_code == 201, response.text
    return response.json()


def seed_dose(backend, **overrides: Any) -> Dict[str, Any]:
    dose = {"id": str(uuid.uuid4()), "schedule_id": "s1", "medication_id": "m1",
            "scheduled_at": "2026-11-23T08:00:00+02:00", "dispensed_at": None,
            "taken_at": None, "status": "pending", "message": ""}
    dose.update(overrides)
    return backend.storage.create_item("dose_logs", dose)


def receive_until(ws, event_name: str, limit: int = 12, timeout: float = 5.0) -> List[Dict[str, Any]]:
    """Read WebSocket messages until ``event_name`` arrives (fails instead of hanging)."""
    seen: List[Dict[str, Any]] = []

    def worker() -> None:
        for _ in range(limit):
            message = ws.receive_json()
            seen.append(message)
            if message["event"] == event_name:
                return

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive() and seen and seen[-1]["event"] == event_name, \
        f"expected {event_name!r}, saw {[m['event'] for m in seen]}"
    return seen


# =========================================================================== medications
class TestMedicationApi:
    def test_create_medication(self, client, backend):
        med = add_medication(client)
        uuid.UUID(med["id"])
        assert med["name"] == "Medicine A"
        assert med["slot"] == 1 and med["quantity_per_dose"] == 1 and med["active"] is True
        assert med["created_at"].endswith("+02:00") or med["created_at"].endswith("+03:00")  # Africa/Cairo
        assert backend.storage.data["medications"][0]["id"] == med["id"]

    def test_name_is_stripped(self, client):
        assert add_medication(client, name="  Aspirin  ")["name"] == "Aspirin"

    def test_list_and_get(self, client):
        first = add_medication(client, slot=1)
        second = add_medication(client, name="B", slot=2)
        listed = client.get("/api/medications").json()
        assert {m["id"] for m in listed} == {first["id"], second["id"]}
        fetched = client.get(f"/api/medications/{second['id']}")
        assert fetched.status_code == 200 and fetched.json()["name"] == "B"

    @pytest.mark.parametrize("body", [
        {"slot": 1},                                  # missing name
        {"name": "", "slot": 1},
        {"name": "   ", "slot": 1},
        {"name": "A"},                                # missing slot
        {"name": "A", "slot": 0},
        {"name": "A", "slot": -3},
        {"name": "A", "slot": "x"},
        {"name": "A", "slot": 1.5},
        {"name": "A", "slot": True},
        {"name": "A", "slot": 4},                     # only the three fixed slots exist
        {"name": "A", "slot": 1, "quantity_per_dose": 0},
        {"name": "A", "slot": 1, "quantity_per_dose": -1},
        {"name": "A", "slot": 1, "unknown_field": 1},
    ])
    def test_invalid_input_rejected(self, client, backend, body):
        response = client.post("/api/medications", json=body)
        assert response.status_code == 422
        assert backend.storage.data["medications"] == []

    @pytest.mark.parametrize("slot", [1, 2, 3])
    def test_the_three_fixed_slots_are_accepted(self, client, slot):
        assert add_medication(client, slot=slot)["slot"] == slot

    @pytest.mark.parametrize("slot", [4, 5, 999])
    def test_slots_beyond_the_three_fixed_ones_are_rejected(self, client, slot):
        # Replaces the Phase-1 'no invented slot limit' test: the hardware really has exactly 3 slots.
        assert client.post("/api/medications", json={"name": "A", "slot": slot}).status_code == 422

    def test_update_to_a_non_fixed_slot_is_rejected(self, client):
        med = add_medication(client)
        assert client.put(f"/api/medications/{med['id']}", json={"slot": 7}).status_code == 422

    def test_active_slot_conflict(self, client):
        add_medication(client, slot=1)
        response = client.post("/api/medications", json={"name": "B", "slot": 1})
        assert response.status_code == 409

    def test_inactive_medication_does_not_hold_slot(self, client):
        add_medication(client, slot=1, active=False)
        assert add_medication(client, name="B", slot=1)["slot"] == 1

    def test_reactivating_into_taken_slot_conflicts(self, client):
        old = add_medication(client, slot=1, active=False)
        add_medication(client, name="B", slot=1)
        assert client.put(f"/api/medications/{old['id']}", json={"active": True}).status_code == 409

    def test_missing_medication_404(self, client):
        assert client.get("/api/medications/nope").status_code == 404
        assert client.put("/api/medications/nope", json={"name": "x"}).status_code == 404
        assert client.delete("/api/medications/nope").status_code == 404

    def test_update_medication(self, client):
        med = add_medication(client)
        response = client.put(f"/api/medications/{med['id']}",
                              json={"name": "Renamed", "quantity_per_dose": 2})
        assert response.status_code == 200
        body = response.json()
        assert body["name"] == "Renamed" and body["quantity_per_dose"] == 2
        assert body["slot"] == 1 and body["disabled_schedule_ids"] == []

    @pytest.mark.parametrize("body", [{}, {"name": None}, {"slot": 0}, {"bogus": 1}])
    def test_invalid_update_rejected(self, client, body):
        med = add_medication(client)
        assert client.put(f"/api/medications/{med['id']}", json=body).status_code == 422

    def test_update_slot_conflict(self, client):
        add_medication(client, slot=1)
        other = add_medication(client, name="B", slot=2)
        assert client.put(f"/api/medications/{other['id']}", json={"slot": 1}).status_code == 409

    def test_deactivation_disables_schedules(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        assert sched["id"] in job_ids()
        backend.scheduler.calls.clear()

        response = client.put(f"/api/medications/{med['id']}", json={"active": False})

        assert response.status_code == 200
        assert response.json()["disabled_schedule_ids"] == [sched["id"]]
        assert ("remove_schedule", sched["id"]) in backend.scheduler.calls
        assert sched["id"] not in job_ids()                                   # the REAL job is gone
        assert backend.storage.get_by_id("schedules", sched["id"])["enabled"] is False
        assert backend.storage.get_by_id("medications", med["id"])["active"] is False

    def test_deactivation_scheduler_failure_leaves_medication_unchanged(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        backend.scheduler.fail_on = {"remove_schedule"}
        response = client.put(f"/api/medications/{med['id']}", json={"active": False})
        assert response.status_code == 500
        assert "secret" not in response.text
        assert backend.storage.get_by_id("medications", med["id"])["active"] is True
        assert backend.storage.get_by_id("schedules", sched["id"])["enabled"] is True
        assert sched["id"] in job_ids()                                       # scheduler converged to storage

    def test_delete_medication(self, client, backend):
        med = add_medication(client)
        response = client.delete(f"/api/medications/{med['id']}")
        assert response.status_code == 200
        assert backend.storage.data["medications"] == []

    def test_delete_blocked_by_schedule(self, client, backend):
        med = add_medication(client)
        add_schedule(client, med["id"])
        assert client.delete(f"/api/medications/{med['id']}").status_code == 409
        assert len(backend.storage.data["medications"]) == 1

    def test_delete_blocked_by_dose_log(self, client, backend):
        med = add_medication(client)
        seed_dose(backend, medication_id=med["id"])
        assert client.delete(f"/api/medications/{med['id']}").status_code == 409


# =========================================================================== schedules
class TestScheduleApi:
    def test_create_registers_with_the_real_scheduler(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"], days=[4, 0, 2])
        uuid.UUID(sched["id"])
        assert sched["days"] == [0, 2, 4]
        assert sched["end_date"] is None
        assert backend.scheduler.calls == [("register_schedule", sched)]
        assert backend.storage.get_by_id("schedules", sched["id"]) == sched
        jobs = scheduler_service.get_scheduler_status()["jobs"]
        assert [j["schedule_id"] for j in jobs] == [sched["id"]] and jobs[0]["next_run_time"]

    def test_create_disabled_is_not_registered(self, client, backend):
        med = add_medication(client)
        add_schedule(client, med["id"], enabled=False)
        assert backend.scheduler.calls == [] and job_ids() == set()

    def test_list_and_get(self, client):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        assert [s["id"] for s in client.get("/api/schedules").json()] == [sched["id"]]
        assert client.get(f"/api/schedules/{sched['id']}").json()["time"] == sched["time"]
        assert client.get("/api/schedules/nope").status_code == 404

    @pytest.mark.parametrize("bad_time", ["8:00", "24:00", "12:60", "abc", "08:00:00", "", "8am"])
    def test_invalid_time(self, client, backend, bad_time):
        med = add_medication(client)
        response = client.post("/api/schedules", json=schedule_body(med["id"], time=bad_time))
        assert response.status_code == 422
        assert backend.storage.data["schedules"] == []

    @pytest.mark.parametrize("bad_days", [[], [7], [-1], [1, 1], ["a"], [True], [1.5], "0"])
    def test_invalid_days(self, client, backend, bad_days):
        med = add_medication(client)
        response = client.post("/api/schedules", json=schedule_body(med["id"], days=bad_days))
        assert response.status_code == 422
        assert backend.storage.data["schedules"] == []

    @pytest.mark.parametrize("dates", [
        {"start_date": "2026-13-01"},
        {"start_date": "not-a-date"},
        {"start_date": "2026-11-23", "end_date": "2026-11-22"},
    ])
    def test_invalid_dates(self, client, dates):
        med = add_medication(client)
        assert client.post("/api/schedules", json=schedule_body(med["id"], **dates)).status_code == 422

    def test_end_date_today_is_allowed(self, client):
        med = add_medication(client)
        sched = add_schedule(client, med["id"], end_date=today().isoformat())
        assert sched["end_date"] == today().isoformat()

    def test_missing_medication(self, client, backend):
        response = client.post("/api/schedules", json=schedule_body("nope"))
        assert response.status_code == 404
        assert backend.scheduler.calls == []

    def test_inactive_medication_cannot_get_enabled_schedule(self, client):
        med = add_medication(client, active=False)
        assert client.post("/api/schedules", json=schedule_body(med["id"])).status_code == 409

    # ---- D-5: ended schedules and scheduler failures --------------------------------------
    def test_enabled_schedule_with_past_end_date_is_rejected_422(self, client, backend):
        med = add_medication(client)
        past = (today() - timedelta(days=1)).isoformat()
        response = client.post("/api/schedules", json=schedule_body(
            med["id"], start_date=(today() - timedelta(days=5)).isoformat(), end_date=past))
        assert response.status_code == 422
        assert backend.storage.data["schedules"] == [] and backend.scheduler.calls == []

    def test_disabled_schedule_with_past_end_date_is_allowed_but_cannot_be_enabled(self, client, backend):
        med = add_medication(client)
        past = (today() - timedelta(days=1)).isoformat()
        sched = add_schedule(client, med["id"], enabled=False,
                             start_date=(today() - timedelta(days=5)).isoformat(), end_date=past)
        assert client.patch(f"/api/schedules/{sched['id']}/toggle").status_code == 422
        assert client.put(f"/api/schedules/{sched['id']}", json={"enabled": True}).status_code == 422
        assert backend.storage.get_by_id("schedules", sched["id"])["enabled"] is False
        assert job_ids() == set()

    def test_setting_a_past_end_date_on_an_enabled_schedule_is_rejected(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        response = client.put(f"/api/schedules/{sched['id']}",
                              json={"end_date": (today() - timedelta(days=1)).isoformat(),
                                    "start_date": (today() - timedelta(days=3)).isoformat()})
        assert response.status_code == 422
        assert backend.storage.get_by_id("schedules", sched["id"])["end_date"] is None
        assert sched["id"] in job_ids()

    def test_registration_exception_rolls_back(self, client, backend):
        med = add_medication(client)
        backend.scheduler.fail_on = {"register_schedule"}
        response = client.post("/api/schedules", json=schedule_body(med["id"]))
        assert response.status_code == 500
        assert "secret" not in response.text and "boom" not in response.text
        assert backend.storage.data["schedules"] == [] and job_ids() == set()

    def test_registration_returning_false_is_a_failure_and_rolls_back(self, client, backend):
        med = add_medication(client)
        backend.scheduler.return_false = {"register_schedule"}
        response = client.post("/api/schedules", json=schedule_body(med["id"]))
        assert response.status_code == 500
        assert backend.storage.data["schedules"] == [] and job_ids() == set()

    def test_update_enabled_schedule_calls_update_schedule(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        backend.scheduler.calls.clear()
        new_time = safe_time(7)
        response = client.put(f"/api/schedules/{sched['id']}", json={"time": new_time})
        assert response.status_code == 200 and response.json()["time"] == new_time
        assert backend.scheduler.names() == ["update_schedule"]
        assert backend.scheduler.calls[0][1]["time"] == new_time
        trigger = scheduler_service.get_scheduler_status()["jobs"][0]["trigger"]
        assert f"hour='{int(new_time[:2])}'" in trigger and f"minute='{int(new_time[3:])}'" in trigger

    def test_update_to_disabled_removes_job(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        backend.scheduler.calls.clear()
        response = client.put(f"/api/schedules/{sched['id']}", json={"enabled": False})
        assert response.status_code == 200 and response.json()["enabled"] is False
        assert backend.scheduler.calls == [("remove_schedule", sched["id"])]
        assert job_ids() == set()

    def test_update_to_enabled_registers_job(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"], enabled=False)
        response = client.put(f"/api/schedules/{sched['id']}", json={"enabled": True})
        assert response.status_code == 200
        assert backend.scheduler.names() == ["register_schedule"] and job_ids() == {sched["id"]}

    def test_update_validation(self, client):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        url = f"/api/schedules/{sched['id']}"
        assert client.put(url, json={"time": "25:00"}).status_code == 422
        assert client.put(url, json={"days": [1, 1]}).status_code == 422
        assert client.put(url, json={}).status_code == 422
        assert client.put(url, json={"medication_id": "nope"}).status_code == 404
        assert client.put("/api/schedules/nope", json={"time": "09:00"}).status_code == 404

    def test_update_merged_date_range_validated(self, client):
        med = add_medication(client)
        sched = add_schedule(client, med["id"], end_date=(today() + timedelta(days=10)).isoformat())
        response = client.put(f"/api/schedules/{sched['id']}",
                              json={"start_date": (today() + timedelta(days=30)).isoformat()})
        assert response.status_code == 422

    def test_end_date_can_be_cleared(self, client):
        med = add_medication(client)
        sched = add_schedule(client, med["id"], end_date=(today() + timedelta(days=10)).isoformat())
        response = client.put(f"/api/schedules/{sched['id']}", json={"end_date": None})
        assert response.status_code == 200 and response.json()["end_date"] is None

    def test_update_scheduler_exception_rolls_back_and_resyncs(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        original_trigger = scheduler_service.get_scheduler_status()["jobs"][0]["trigger"]
        backend.scheduler.fail_on = {"update_schedule"}
        response = client.put(f"/api/schedules/{sched['id']}", json={"time": safe_time(8)})
        assert response.status_code == 500 and "boom" not in response.text
        assert backend.storage.get_by_id("schedules", sched["id"])["time"] == sched["time"]
        assert "reload_schedules" in backend.scheduler.names()
        assert scheduler_service.get_scheduler_status()["jobs"][0]["trigger"] == original_trigger

    def test_update_returning_false_is_a_failure_and_rolls_back(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        backend.scheduler.return_false = {"update_schedule"}
        response = client.put(f"/api/schedules/{sched['id']}", json={"time": safe_time(8)})
        assert response.status_code == 500
        assert backend.storage.get_by_id("schedules", sched["id"])["time"] == sched["time"]

    def test_toggle_on_returning_false_is_a_failure_and_rolls_back(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"], enabled=False)
        backend.scheduler.return_false = {"register_schedule"}
        assert client.patch(f"/api/schedules/{sched['id']}/toggle").status_code == 500
        assert backend.storage.get_by_id("schedules", sched["id"])["enabled"] is False
        assert job_ids() == set()

    def test_toggle_flips_and_syncs(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        backend.scheduler.calls.clear()

        off = client.patch(f"/api/schedules/{sched['id']}/toggle")
        assert off.status_code == 200 and off.json()["enabled"] is False
        assert backend.scheduler.calls == [("remove_schedule", sched["id"])]
        assert backend.storage.get_by_id("schedules", sched["id"])["enabled"] is False
        assert job_ids() == set()

        on = client.patch(f"/api/schedules/{sched['id']}/toggle")
        assert on.json()["enabled"] is True
        assert backend.scheduler.names() == ["remove_schedule", "register_schedule"]
        assert job_ids() == {sched["id"]}

    def test_toggle_explicit_value_is_idempotent(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        backend.scheduler.calls.clear()
        response = client.patch(f"/api/schedules/{sched['id']}/toggle", params={"enabled": "true"})
        assert response.status_code == 200 and response.json()["enabled"] is True
        assert backend.scheduler.calls == []

    def test_toggle_missing_schedule(self, client):
        assert client.patch("/api/schedules/nope/toggle").status_code == 404

    def test_toggle_on_blocked_for_inactive_medication(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"], enabled=False)
        backend.storage.update_item("medications", med["id"], {"active": False})
        assert client.patch(f"/api/schedules/{sched['id']}/toggle").status_code == 409

    def test_delete_removes_job_and_keeps_dose_logs(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        dose = seed_dose(backend, schedule_id=sched["id"], medication_id=med["id"])
        backend.scheduler.calls.clear()

        response = client.delete(f"/api/schedules/{sched['id']}")

        assert response.status_code == 200
        assert backend.scheduler.calls == [("remove_schedule", sched["id"])]
        assert backend.storage.data["schedules"] == [] and job_ids() == set()
        assert backend.storage.get_by_id("dose_logs", dose["id"]) is not None

    def test_delete_scheduler_failure_keeps_schedule(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        backend.scheduler.fail_on = {"remove_schedule"}
        response = client.delete(f"/api/schedules/{sched['id']}")
        assert response.status_code == 500
        assert len(backend.storage.data["schedules"]) == 1 and job_ids() == {sched["id"]}

    def test_delete_missing(self, client):
        assert client.delete("/api/schedules/nope").status_code == 404


# =========================================================================== doses
class TestDoseApi:
    def test_list_and_get(self, client, backend):
        dose = seed_dose(backend)
        assert [d["id"] for d in client.get("/api/doses").json()] == [dose["id"]]
        fetched = client.get(f"/api/doses/{dose['id']}")
        assert fetched.status_code == 200 and fetched.json()["status"] == "pending"
        assert client.get("/api/doses/nope").status_code == 404

    def test_filters(self, client, backend):
        a = seed_dose(backend, status="taken", medication_id="m1", schedule_id="s1",
                      scheduled_at="2026-11-23T08:00:00+02:00")
        b = seed_dose(backend, status="missed", medication_id="m2", schedule_id="s2",
                      scheduled_at="2026-11-24T20:00:00+02:00")

        def ids(**params: str) -> Set[str]:
            return {d["id"] for d in client.get("/api/doses", params=params).json()}

        assert ids(status="taken") == {a["id"]}
        assert ids(medication_id="m2") == {b["id"]}
        assert ids(schedule_id="s1") == {a["id"]}
        assert ids(date="2026-11-24") == {b["id"]}
        assert ids(status="taken", medication_id="m2") == set()
        assert ids() == {a["id"], b["id"]}

    def test_invalid_filters(self, client):
        assert client.get("/api/doses", params={"status": "eaten"}).status_code == 422
        assert client.get("/api/doses", params={"date": "yesterday"}).status_code == 422

    # ---- confirmation (real service state machine) ------------------------------------------
    def test_confirm_dispensed_dose(self, client, backend):
        dose = seed_dose(backend, status="dispensed")
        response = client.post(f"/api/doses/{dose['id']}/confirm")
        assert response.status_code == 200
        body = response.json()
        assert body["dose"]["status"] == "taken" and body["dose"]["taken_at"]
        assert body["result"]["success"] is True

    @pytest.mark.parametrize("status", ["pending", "dispensing", "missed", "failed", "taken"])
    def test_confirm_rejected_for_invalid_state(self, client, backend, status):
        dose = seed_dose(backend, status=status)
        response = client.post(f"/api/doses/{dose['id']}/confirm")
        assert response.status_code == 409
        assert backend.storage.get_by_id("dose_logs", dose["id"])["status"] == status

    def test_confirm_missing_dose(self, client, backend):
        assert client.post("/api/doses/nope/confirm").status_code == 404

    def test_confirm_unexpected_service_error_is_safe(self, client, backend, monkeypatch):
        dose = seed_dose(backend, status="dispensed")

        def explode(dose_id: str) -> dict:
            raise RuntimeError("/home/pi/secret.json corrupted")

        monkeypatch.setattr(doses, "confirm_dose_taken", explode)
        response = client.post(f"/api/doses/{dose['id']}/confirm")
        assert response.status_code == 500 and "secret" not in response.text

    @pytest.mark.parametrize("code,status", [("not_found", 404), ("invalid_state", 409), ("other", 409)])
    def test_confirm_never_reports_success_when_the_core_says_it_failed(self, client, monkeypatch, code, status):
        monkeypatch.setattr(doses, "confirm_dose_taken",
                            lambda dose_id: {"success": False, "code": code, "message": "core says no"})
        response = client.post("/api/doses/anything/confirm")
        assert response.status_code == status and response.json()["detail"] == "core says no"

    # ---- manual dispensing through the REAL service + MockHardware --------------------------
    def _schedule(self, client, slot: int = 1, **sched_overrides) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        med = add_medication(client, name=f"Med {slot}", slot=slot)
        return med, add_schedule(client, med["id"], **sched_overrides)

    def test_manual_dispense_success_is_unverified_and_not_taken(self, client, backend):
        med, sched = self._schedule(client, slot=2)
        response = client.post(f"/api/doses/dispense/{sched['id']}")
        assert response.status_code == 200
        body = response.json()
        assert body["dose"]["status"] == "dispensed" and body["dose"]["taken_at"] is None
        assert body["verified"] is None and "NOT verified" in body["message"]
        assert body["result"]["slot"] == 2 and body["result"]["verification"] == "none"
        assert backend.hw.activation_log == [2]                          # only motor 2 was activated
        assert backend.hw.commanded_steps[2] == backend.hw.steps_per_revolution
        assert backend.storage.data["dose_logs"][0]["status"] == "dispensed"

    def test_manual_dispense_with_pill_sensor_reports_sensor_verification(self, client, backend):
        use_hardware(MockHardware(pill_sensor=True))
        _, sched = self._schedule(client)
        body = client.post(f"/api/doses/dispense/{sched['id']}").json()
        assert body["verified"] is True and body["result"]["verification"] == "sensor"

    def test_manual_dispense_quantity_is_that_many_revolutions(self, client, backend):
        med = add_medication(client, slot=3, quantity_per_dose=2)
        sched = add_schedule(client, med["id"])
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 200
        assert backend.hw.commanded_steps[3] == 2 * backend.hw.steps_per_revolution
        assert backend.hw.activations == {1: 0, 2: 0, 3: 1}

    def test_manual_dispense_missing_schedule(self, client, backend):
        assert client.post("/api/doses/dispense/nope").status_code == 404
        assert backend.hw.activation_log == []

    def test_manual_dispense_disabled_schedule(self, client, backend):
        _, sched = self._schedule(client, enabled=False)
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 409
        assert backend.hw.activation_log == []

    def test_manual_dispense_inactive_medication(self, client, backend):
        med, sched = self._schedule(client)
        backend.storage.update_item("medications", med["id"], {"active": False})
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 409
        assert backend.hw.activation_log == []

    def test_manual_dispense_on_a_weekday_not_scheduled_is_rejected(self, client, backend):
        other_day = (now_cairo().weekday() + 1) % 7
        _, sched = self._schedule(client, days=[other_day])
        response = client.post(f"/api/doses/dispense/{sched['id']}")
        assert response.status_code == 409 and "weekday" in response.json()["detail"]
        assert backend.hw.activation_log == [] and backend.storage.data["dose_logs"] == []

    def test_manual_dispense_before_start_date_or_after_end_date_is_rejected(self, client, backend):
        _, future = self._schedule(client, start_date=(today() + timedelta(days=2)).isoformat())
        assert client.post(f"/api/doses/dispense/{future['id']}").status_code == 409
        med = add_medication(client, name="Other", slot=2)
        ended = add_schedule(client, med["id"], end_date=today().isoformat())
        backend.storage.update_item("schedules", ended["id"],
                                    {"end_date": (today() - timedelta(days=1)).isoformat(),
                                     "start_date": (today() - timedelta(days=3)).isoformat()})
        assert client.post(f"/api/doses/dispense/{ended['id']}").status_code == 409
        assert backend.hw.activation_log == []

    @pytest.mark.parametrize("state,code", [("moving", 409), ("dispensing", 409)])
    def test_manual_dispense_blocked_while_the_device_is_moving(self, client, backend, state, code):
        _, sched = self._schedule(client)
        json_storage.update_device({"status": state})
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == code
        assert backend.hw.activation_log == []

    def test_manual_dispense_blocked_when_hardware_is_offline(self, client, backend):
        _, sched = self._schedule(client)
        use_hardware(MotorController(config=None, sleep=lambda s: None))     # real class, unconfigured
        response = client.post(f"/api/doses/dispense/{sched['id']}")
        assert response.status_code == 503
        assert "RPi.GPIO" not in sys.modules                                  # nothing tried to touch GPIO
        assert backend.storage.data["dose_logs"] == []

    def test_manual_dispense_device_status_unreadable(self, client, backend, monkeypatch):
        _, sched = self._schedule(client)
        monkeypatch.setattr(doses, "get_device_status", lambda: (_ for _ in ()).throw(ConnectionError("gone")))
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 503
        assert backend.hw.activation_log == []

    def test_manual_dispense_duplicate_protection_same_day(self, client, backend):
        _, sched = self._schedule(client)
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 200
        second = client.post(f"/api/doses/dispense/{sched['id']}")
        assert second.status_code == 409 and "already processed" in second.json()["detail"]
        assert backend.hw.activation_log == [1] and len(backend.storage.data["dose_logs"]) == 1

    def test_manual_dispense_api_lock_rejects_a_concurrent_request(self, client, backend):
        _, sched = self._schedule(client)
        assert doses._dispense_lock.acquire(blocking=False)
        try:
            response = client.post(f"/api/doses/dispense/{sched['id']}")
        finally:
            doses._dispense_lock.release()
        assert response.status_code == 409 and backend.hw.activation_log == []
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 200   # lock was released

    def test_motor_failure_is_503_marks_the_slot_unknown_and_is_never_a_success(self, client, backend):
        _, sched = self._schedule(client, slot=2)
        backend.hw.simulate(motor_fails=True)
        response = client.post(f"/api/doses/dispense/{sched['id']}")
        assert response.status_code == 503
        dose = backend.storage.data["dose_logs"][0]
        assert dose["status"] == "failed" and dose["dispensed_at"] is None
        assert backend.hw.is_slot_ready(2)[0] is False
        # same occurrence is never repeated automatically: the motor already moved
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 409
        assert backend.hw.activations[2] == 1

    def test_failure_without_motor_activity_can_be_retried_on_the_same_dose(self, client, backend):
        _, sched = self._schedule(client)
        backend.hw.simulate(hardware_error=True)
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 503
        failed = backend.storage.data["dose_logs"][0]
        assert failed["status"] == "failed" and failed["message"].startswith("Not dispensed (no motor activity)")
        backend.hw.reset_failures()
        retry = client.post(f"/api/doses/dispense/{sched['id']}")
        assert retry.status_code == 200 and retry.json()["dose"]["id"] == failed["id"]
        assert len(backend.storage.data["dose_logs"]) == 1

    def test_interrupted_cycle_is_503(self, client, backend):
        _, sched = self._schedule(client)
        backend.hw.simulate(interrupted=True)
        response = client.post(f"/api/doses/dispense/{sched['id']}")
        assert response.status_code == 503 and "interrupted" in response.json()["detail"]
        assert backend.hw.is_slot_ready(1)[0] is False

    def test_pill_sensor_missing_pill_is_503(self, client, backend):
        use_hardware(MockHardware(pill_sensor=True))
        hardware.get_hardware().simulate(pill_not_detected=True)
        _, sched = self._schedule(client)
        response = client.post(f"/api/doses/dispense/{sched['id']}")
        assert response.status_code == 503 and "did not detect a pill" in response.json()["detail"]
        assert backend.storage.data["dose_logs"][0]["status"] == "failed"

    def test_an_unready_slot_is_refused_without_motion_while_other_slots_still_work(self, client, backend):
        _, one = self._schedule(client, slot=1)
        _, two = self._schedule(client, slot=2)
        backend.hw.mark_slot_unknown(1, "test: mechanism position unknown")
        refused = client.post(f"/api/doses/dispense/{one['id']}")
        assert refused.status_code == 409 and backend.hw.activation_log == []
        assert client.post(f"/api/doses/dispense/{two['id']}").status_code == 200
        assert backend.hw.activation_log == [2]

    @pytest.mark.parametrize("exc,status", [(ConnectionError("motor driver offline"), 503),
                                            (TimeoutError("slow"), 503), (RuntimeError("/home/pi/x"), 500)])
    def test_unexpected_service_exceptions_are_safe_and_release_the_lock(self, client, backend, monkeypatch, exc, status):
        _, sched = self._schedule(client)

        def explode(schedule_id: str) -> dict:
            raise exc

        monkeypatch.setattr(doses, "dispense_medication", explode)
        response = client.post(f"/api/doses/dispense/{sched['id']}")
        assert response.status_code == status and "/home/pi" not in response.text
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == status   # lock was freed

    @pytest.mark.parametrize("code,status", [
        ("not_found", 404), ("duplicate", 409), ("missed", 409), ("validation", 409), ("slot_not_ready", 409),
        ("invalid_state", 409), ("hardware_unavailable", 503), ("hardware_failure", 503),
        ("interrupted", 503), ("pill_not_detected", 503)])
    def test_core_result_codes_map_to_the_agreed_http_status(self, client, monkeypatch, code, status):
        """D-1: the API reads the core's ``success`` field and never answers 200 for a failure."""
        _, sched = self._schedule(client)
        monkeypatch.setattr(doses, "dispense_medication",
                            lambda schedule_id: {"success": False, "code": code, "message": "core: no"})
        response = client.post(f"/api/doses/dispense/{sched['id']}")
        assert response.status_code == status and response.json()["detail"] == "core: no"

    def test_unknown_failure_code_is_never_200(self, client, monkeypatch):
        _, sched = self._schedule(client)
        monkeypatch.setattr(doses, "dispense_medication",
                            lambda schedule_id: {"success": False, "code": "???", "message": "x", "dose_id": "d"})
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 503
        monkeypatch.setattr(doses, "dispense_medication",
                            lambda schedule_id: {"success": False, "message": "x"})
        assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 409

    def test_error_messages_never_contain_file_system_paths(self, client, monkeypatch):
        _, sched = self._schedule(client)
        monkeypatch.setattr(doses, "dispense_medication", lambda schedule_id: {
            "success": False, "code": "hardware_failure", "message": "cannot open /home/pi/hardware.json now"})
        detail = client.post(f"/api/doses/dispense/{sched['id']}").json()["detail"]
        assert "/home/pi" not in detail and "<path>" in detail


# =========================================================================== device
class TestDeviceApi:
    def test_status_reports_three_independent_slots(self, client, backend):
        response = client.get("/api/device/status")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "idle" and body["hardware_mode"] == "mock" and body["operational"] is True
        assert set(body["slots"]) == {"1", "2", "3"} and all(s["ready"] for s in body["slots"].values())
        assert body["hardware"]["position_feedback"] is False

    def test_status_shows_error_when_a_slot_needs_recovery(self, client, backend):
        backend.hw.mark_slot_unknown(2, "test")
        body = client.get("/api/device/status").json()
        assert body["status"] == "error" and body["slots"]["2"]["ready"] is False
        assert body["slots"]["1"]["ready"] is True

    def test_status_unavailable(self, client, backend, monkeypatch):
        monkeypatch.setattr(device, "get_device_status", lambda: (_ for _ in ()).throw(ConnectionError("no")))
        assert client.get("/api/device/status").status_code == 503

    def test_status_never_leaks_paths(self, client, monkeypatch):
        monkeypatch.setattr(device, "get_device_status", lambda: {"status": "idle", "hardware_error": "bad /home/pi/hw.json"})
        assert "/home/pi" not in client.get("/api/device/status").text

    def test_scheduler_status_is_the_real_scheduler(self, client):
        body = client.get("/api/device/scheduler").json()
        assert body["running"] is True and body["timezone"] == "Africa/Cairo" and body["job_count"] == 0
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        body = client.get("/api/device/scheduler").json()
        assert [j["schedule_id"] for j in body["jobs"]] == [sched["id"]]

    def test_scheduler_status_failure(self, client, backend):
        backend.scheduler.fail_on = {"get_scheduler_status"}
        response = client.get("/api/device/scheduler")
        assert response.status_code == 503 and "secret" not in response.text

    def test_health_ok_in_mock_mode(self, client):
        body = client.get("/api/device/health").json()
        assert body["backend"] == "running" and body["status"] == "ok"
        assert body["device_available"] is True and body["device_status"] == "idle"
        assert body["hardware_mode"] == "mock" and "Mock" in body["note"]
        assert body["slots_ready"] == {"1": True, "2": True, "3": True}

    def test_health_mode_comes_from_the_core(self, client, monkeypatch):
        body = client.get("/api/device/health").json()
        assert body["hardware_mode"] == hardware.get_hardware_mode() == "mock"

    def test_health_degraded_when_hardware_is_offline(self, client, backend):
        use_hardware(MotorController(config=None, sleep=lambda s: None))
        body = client.get("/api/device/health").json()
        assert body["status"] == "degraded" and body["device_available"] is False
        assert body["device_status"] == "offline" and "not independently verified" in body["note"]

    def test_health_degraded_when_a_slot_needs_recovery(self, client, backend):
        backend.hw.mark_slot_unknown(3, "test")
        body = client.get("/api/device/health").json()
        assert body["status"] == "degraded" and body["slots_ready"]["3"] is False

    def test_health_when_device_status_unreadable(self, client, backend, monkeypatch):
        monkeypatch.setattr(device, "get_device_status", lambda: (_ for _ in ()).throw(RuntimeError("unreadable")))
        response = client.get("/api/device/health")
        assert response.status_code == 200  # backend itself is alive
        body = response.json()
        assert body["backend"] == "running" and body["device_available"] is False
        assert body["device_status"] == "unknown" and body["status"] == "degraded"

    # ---- emergency stop (software only) ------------------------------------------------------
    def test_emergency_stop_when_idle_goes_through_the_core(self, client, backend):
        response = client.post("/api/device/emergency-stop")
        assert response.status_code == 200
        body = response.json()
        assert body["success"] is True and body["interrupted_slots"] == []
        assert backend.hw.count_calls("stop") == 1                       # via the hardware abstraction
        assert "NOT a certified" in body["note"] and "power switch" in body["note"]

    def test_emergency_stop_failure_is_503_not_success(self, client, monkeypatch):
        monkeypatch.setattr(device, "core_emergency_stop", lambda: {"success": False, "message": "no /dev/gpiomem"})
        response = client.post("/api/device/emergency-stop")
        assert response.status_code == 503 and "/dev" not in response.text
        monkeypatch.setattr(device, "core_emergency_stop", lambda: (_ for _ in ()).throw(RuntimeError("x")))
        assert client.post("/api/device/emergency-stop").status_code == 503

    def test_emergency_stop_during_a_cycle_interrupts_only_that_slot(self, client, backend):
        started, proceed = threading.Event(), threading.Event()

        def hold(slot: int) -> None:
            started.set()
            proceed.wait(5)

        use_hardware(MockHardware(motion_hook=hold))
        hw = hardware.get_hardware()
        _, one = TestDoseApi()._schedule(client, slot=1)
        _, two = TestDoseApi()._schedule(client, slot=2)
        box: Dict[str, Any] = {}
        worker = threading.Thread(target=lambda: box.update(r=client.post(f"/api/doses/dispense/{one['id']}")))
        worker.start()
        assert started.wait(5)
        stop = client.post("/api/device/emergency-stop")
        proceed.set()
        worker.join(10)

        assert stop.status_code == 200 and stop.json()["interrupted_slots"] == [1]
        assert box["r"].status_code == 503 and "interrupted" in box["r"].json()["detail"]
        assert hw.is_slot_ready(1)[0] is False and hw.is_slot_ready(2)[0] and hw.is_slot_ready(3)[0]
        status = client.get("/api/device/status").json()
        assert status["status"] == "error" and status["slots"]["1"]["ready"] is False
        hw.motion_hook = None
        assert client.post(f"/api/doses/dispense/{two['id']}").status_code == 200   # healthy slot still works

    # ---- per-slot recovery ----------------------------------------------------------------
    def test_recover_slot_marks_only_that_slot_ready_and_is_not_sensor_verified(self, client, backend):
        backend.hw.mark_slot_unknown(1, "test")
        backend.hw.mark_slot_unknown(3, "test")
        response = client.post("/api/device/slots/1/recover", json={"confirm_aligned": True, "note": "aligned by hand"})
        assert response.status_code == 200
        body = response.json()
        assert body["success"] is True and body["verified"] is False and "Operator-attested" in body["note"]
        assert backend.hw.is_slot_ready(1)[0] is True and backend.hw.is_slot_ready(3)[0] is False

    @pytest.mark.parametrize("body", [{}, {"confirm_aligned": False}, {"confirm_aligned": "yes"},
                                      {"confirm_aligned": 1}, {"confirm_aligned": True, "extra": 1}])
    def test_recover_slot_requires_explicit_operator_confirmation(self, client, backend, body):
        backend.hw.mark_slot_unknown(1, "test")
        assert client.post("/api/device/slots/1/recover", json=body).status_code == 422
        assert backend.hw.is_slot_ready(1)[0] is False

    @pytest.mark.parametrize("slot", [0, 4, 99, -1])
    def test_recover_unknown_slot_is_404(self, client, slot):
        assert client.post(f"/api/device/slots/{slot}/recover", json={"confirm_aligned": True}).status_code == 404

    def test_recover_when_hardware_is_unavailable_is_503(self, client, backend):
        use_hardware(MotorController(config=None, sleep=lambda s: None))
        assert client.post("/api/device/slots/1/recover", json={"confirm_aligned": True}).status_code == 503


# =========================================================================== websocket & events
class FakeWebSocket:
    def __init__(self) -> None:
        self.fail = False
        self.sent: List[Dict[str, Any]] = []
        self.closed = False

    async def accept(self) -> None:
        return None

    async def send_json(self, message: Dict[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("client went away")
        self.sent.append(message)

    async def close(self, code: int = 1000) -> None:
        self.closed = True


class TestWebSocket:
    def test_receives_published_event(self, client):
        with client.websocket_connect("/ws/device") as ws:
            assert ws.receive_json()["event"] == "connected"
            events.publish_event("dispensing_started",
                                 {"schedule_id": "s1", "medication_id": "m1", "slot": 1})
            message = ws.receive_json()
        assert message["event"] == "dispensing_started"
        assert message["data"] == {"schedule_id": "s1", "medication_id": "m1", "slot": 1}
        assert message["timestamp"]

    def test_broadcast_reaches_all_clients(self, client):
        with client.websocket_connect("/ws/device") as one, client.websocket_connect("/ws/device") as two:
            one.receive_json()
            two.receive_json()
            events.publish_event("dose_taken", {"dose_id": "d1"})
            assert one.receive_json()["event"] == "dose_taken"
            assert two.receive_json()["event"] == "dose_taken"

    def test_ping_pong(self, client):
        with client.websocket_connect("/ws/device") as ws:
            ws.receive_json()
            ws.send_text("ping")
            assert ws.receive_json()["event"] == "pong"

    def test_publish_after_client_disconnects_does_not_crash(self, client):
        with client.websocket_connect("/ws/device") as ws:
            ws.receive_json()
        events.publish_event("device_status_changed", {"status": "idle"})  # must not raise
        with client.websocket_connect("/ws/device") as ws:  # server still healthy
            assert ws.receive_json()["event"] == "connected"

    def test_publish_with_no_clients_is_ignored(self, client):
        events.publish_event("sensor_alert", {"detail": "x"})

    def test_failing_clients_are_removed_without_affecting_others(self):
        async def scenario() -> Tuple[int, int, List[Dict[str, Any]]]:
            mgr = ConnectionManager()
            good, bad = FakeWebSocket(), FakeWebSocket()
            await mgr.connect(good)
            await mgr.connect(bad)
            bad.fail = True
            delivered = await mgr.broadcast("dispensing_failed", {"reason": "jam"})
            return delivered, mgr.connection_count, good.sent

        delivered, remaining, good_messages = asyncio.run(scenario())
        assert delivered == 1 and remaining == 1
        assert good_messages[-1]["event"] == "dispensing_failed"

    def test_close_all_closes_and_forgets_clients(self):
        async def scenario() -> Tuple[bool, int]:
            mgr = ConnectionManager()
            ws = FakeWebSocket()
            await mgr.connect(ws)
            await mgr.close_all()
            return ws.closed, mgr.connection_count

        assert asyncio.run(scenario()) == (True, 1 - 1)

    def test_broadcast_threadsafe_without_loop_is_noop(self):
        ConnectionManager().broadcast_threadsafe("dose_taken", {})

    # ---- core events reach WebSocket clients end to end ----------------------------------------
    def test_a_real_dispense_streams_the_core_events_in_order(self, client, backend):
        med = add_medication(client, slot=2)
        sched = add_schedule(client, med["id"])
        with client.websocket_connect("/ws/device") as ws:
            assert ws.receive_json()["event"] == "connected"
            assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 200
            seen = receive_until(ws, "dispensing_completed")
        names = [m["event"] for m in seen]
        assert names.index("dispensing_started") < names.index("dispensing_completed")
        started = next(m for m in seen if m["event"] == "dispensing_started")["data"]
        completed = seen[-1]["data"]
        for payload in (started, completed):                      # D2 payload structure preserved
            assert payload["schedule_id"] == sched["id"] and payload["medication_id"] == med["id"]
            assert payload["slot"] == 2 and payload["dose_id"] and payload["timestamp"]
        assert completed["status"] == "dispensed" and completed["verified"] is None
        assert completed["verification"] == "none" and completed["commanded_steps"] == completed["executed_steps"]
        assert any(m["event"] == "device_status_changed" for m in seen)

    def test_a_failed_dispense_streams_dispensing_failed_and_never_completed(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        backend.hw.simulate(motor_fails=True)
        with client.websocket_connect("/ws/device") as ws:
            ws.receive_json()
            assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 503
            seen = receive_until(ws, "dispensing_failed")
        assert "dispensing_completed" not in [m["event"] for m in seen]
        assert seen[-1]["data"]["slot"] == 1 and seen[-1]["data"]["status"] == "failed"

    def test_confirming_a_dose_streams_dose_taken(self, client, backend):
        med = add_medication(client)
        sched = add_schedule(client, med["id"])
        dose_id = client.post(f"/api/doses/dispense/{sched['id']}").json()["dose"]["id"]
        with client.websocket_connect("/ws/device") as ws:
            ws.receive_json()
            assert client.post(f"/api/doses/{dose_id}/confirm").status_code == 200
            seen = receive_until(ws, "dose_taken")
        assert seen[-1]["data"]["dose_id"] == dose_id

    def test_emergency_stop_and_recovery_stream_device_status_changed(self, client, backend):
        backend.hw.mark_slot_unknown(1, "test")
        with client.websocket_connect("/ws/device") as ws:
            ws.receive_json()
            client.post("/api/device/emergency-stop")
            seen = receive_until(ws, "device_status_changed")
            while seen[-1]["data"].get("reason") != "emergency_stop":
                seen += receive_until(ws, "device_status_changed")
            client.post("/api/device/slots/1/recover", json={"confirm_aligned": True})
            recovered = receive_until(ws, "device_status_changed")
            while recovered[-1]["data"].get("reason") != "slot_recovered":
                recovered += receive_until(ws, "device_status_changed")
        assert seen[-1]["data"]["interrupted_slots"] == [] and recovered[-1]["data"]["slot"] == 1


class TestEventPublisher:
    def test_failing_callback_does_not_stop_others_or_raise(self):
        events.clear_event_callbacks()
        received: List[Tuple[str, dict]] = []

        def broken(event: str, data: dict) -> None:
            raise RuntimeError("listener bug")

        events.register_event_callback(broken)
        events.register_event_callback(lambda event, data: received.append((event, data)))
        try:
            events.publish_event("dose_taken", {"dose_id": "d1"})
        finally:
            events.clear_event_callbacks()
        assert received == [("dose_taken", {"dose_id": "d1"})]

    def test_register_is_idempotent_and_unregister_works(self):
        events.clear_event_callbacks()

        def listener(event: str, data: dict) -> None:
            return None

        events.register_event_callback(listener)
        events.register_event_callback(listener)
        assert events.callback_count() == 1
        events.unregister_event_callback(listener)
        assert events.callback_count() == 0


# =========================================================================== lifecycle & app
class TestLifecycle:
    def test_startup_and_shutdown_sequence(self, backend, test_settings):
        assert scheduler_service.get_scheduler_status()["running"] is False
        with TestClient(app_main.create_app(test_settings)):
            assert scheduler_service.get_scheduler_status()["running"] is True
            assert events.callback_count() == 1
            assert backend.hw.count_calls("stop") == 0
        assert scheduler_service.get_scheduler_status()["running"] is False
        assert events.callback_count() == 0
        assert backend.hw.count_calls("stop") == 1                 # shutdown_hardware de-energised the motors
        assert hardware._hardware is None                          # and forgot the hardware object

    def test_core_events_stop_reaching_websockets_after_shutdown(self, backend, test_settings):
        published: List[str] = []
        with TestClient(app_main.create_app(test_settings)):
            events.register_event_callback(lambda e, d: published.append(e))
            dispensing_service._publish("dose_taken", {"dose_id": "x"})
        before = list(published)
        dispensing_service._publish("dose_taken", {"dose_id": "y"})   # publisher removed: no new delivery
        assert before == ["dose_taken"] and published == before

    def test_hardware_is_shut_down_even_if_scheduler_start_fails(self, backend, test_settings, monkeypatch):
        def boom() -> None:
            raise RuntimeError("scheduler cannot start")

        monkeypatch.setattr(app_main, "start_scheduler", boom)
        with pytest.raises(RuntimeError):
            with TestClient(app_main.create_app(test_settings)):
                pass  # pragma: no cover
        assert events.callback_count() == 0 and backend.hw.count_calls("stop") == 1

    def test_hardware_shutdown_failure_does_not_prevent_clean_exit(self, backend, test_settings, monkeypatch):
        monkeypatch.setattr(app_main, "shutdown_hardware", lambda: (_ for _ in ()).throw(RuntimeError("gpio")))
        with TestClient(app_main.create_app(test_settings)):
            pass
        assert events.callback_count() == 0 and scheduler_service.get_scheduler_status()["running"] is False

    def test_unexpected_error_returns_safe_500(self, backend, test_settings, monkeypatch):
        def explode(collection: str) -> list:
            raise RuntimeError("/home/pi/data.json is corrupt")

        monkeypatch.setattr(medications, "get_all", explode)
        with TestClient(app_main.create_app(test_settings), raise_server_exceptions=False) as c:
            response = c.get("/api/medications")
        assert response.status_code == 500
        assert response.json() == {"detail": "Internal server error"}

    def test_storage_error_returns_503_without_details(self, backend, test_settings, monkeypatch):
        def broken(collection: str) -> list:
            raise json_storage.StorageCorruptedError("/home/pi/data.json is not valid JSON")

        monkeypatch.setattr(medications, "get_all", broken)
        with TestClient(app_main.create_app(test_settings), raise_server_exceptions=False) as c:
            response = c.get("/api/medications")
        assert response.status_code == 503 and response.json() == {"detail": "Storage is unavailable"}

    def test_real_corrupt_data_file_returns_503_and_is_not_modified(self, client, backend):
        path = json_storage.get_data_path()
        path.write_text("{this is not json", encoding="utf-8")
        response = client.get("/api/medications")
        assert response.status_code == 503 and str(backend.tmp) not in response.text
        assert path.read_text(encoding="utf-8") == "{this is not json"        # never silently overwritten

    def test_cors_allows_configured_origin_only(self, client):
        allowed = client.get("/api/device/health", headers={"Origin": "http://localhost:3000"})
        assert allowed.headers.get("access-control-allow-origin") == "http://localhost:3000"
        denied = client.get("/api/device/health", headers={"Origin": "http://evil.example"})
        assert "access-control-allow-origin" not in denied.headers


class TestStaticFrontend:
    def test_static_files_do_not_shadow_api_or_websocket(self, backend, test_settings, tmp_path):
        dist = tmp_path / "out"
        dist.mkdir()
        (dist / "index.html").write_text("<html><body>dashboard</body></html>", encoding="utf-8")
        settings = replace(test_settings, frontend_dist_dir=dist)

        with TestClient(app_main.create_app(settings)) as c:
            home = c.get("/")
            assert home.status_code == 200 and "dashboard" in home.text

            health = c.get("/api/device/health")
            assert health.status_code == 200 and health.json()["backend"] == "running"
            assert c.get("/api/medications").json() == []

            missing = c.get("/api/does-not-exist")
            assert missing.status_code == 404 and "dashboard" not in missing.text

            with c.websocket_connect("/ws/device") as ws:
                assert ws.receive_json()["event"] == "connected"

    def test_api_only_when_no_build_present(self, client):
        assert client.get("/").status_code == 404
        assert client.get("/api/device/health").status_code == 200


class TestConfig:
    API_VARS = ("HOST", "PORT", "LOG_LEVEL", "CORS_ORIGINS", "FRONTEND_DIST")

    def _clean(self, monkeypatch):
        for name in self.API_VARS:
            monkeypatch.delenv(f"PILL_{name}", raising=False)
        monkeypatch.delenv("SPD_HARDWARE_MODE", raising=False)

    def test_defaults_are_safe(self, monkeypatch):
        self._clean(monkeypatch)
        settings = Settings.from_env()
        assert settings.hardware_mode == "mock" and not settings.use_real_hardware
        assert settings.timezone == "Africa/Cairo"
        assert settings.host == "127.0.0.1"

    def test_real_hardware_only_when_explicit_via_spd_variable(self, monkeypatch):
        self._clean(monkeypatch)
        monkeypatch.setenv("SPD_HARDWARE_MODE", "real")
        assert Settings.from_env().use_real_hardware is True

    def test_hardware_and_timezone_are_not_configurable_through_pill_variables(self, monkeypatch):
        """D-2/D-6: PILL_* is for the API only; a stray PILL_HARDWARE_MODE must never enable real GPIO."""
        self._clean(monkeypatch)
        monkeypatch.setenv("PILL_HARDWARE_MODE", "real")
        monkeypatch.setenv("PILL_TIMEZONE", "Mars/Olympus")
        settings = Settings.from_env()
        assert settings.hardware_mode == "mock" and settings.timezone == "Africa/Cairo"

    def test_api_and_core_use_the_same_hardware_mode(self, monkeypatch):
        self._clean(monkeypatch)
        for mode in ("mock", "real"):
            monkeypatch.setenv("SPD_HARDWARE_MODE", mode)
            assert Settings.from_env().hardware_mode == hardware.get_hardware_mode() == mode

    @pytest.mark.parametrize("name,value", [
        ("SPD_HARDWARE_MODE", "gpio"), ("PILL_PORT", "abc"), ("PILL_PORT", "70000"), ("PILL_LOG_LEVEL", "LOUD")])
    def test_invalid_values_fail_fast(self, monkeypatch, name, value):
        self._clean(monkeypatch)
        monkeypatch.setenv(name, value)
        with pytest.raises(ConfigError):
            Settings.from_env()

    def test_cors_origins_parsed(self, monkeypatch):
        self._clean(monkeypatch)
        monkeypatch.setenv("PILL_CORS_ORIGINS", "http://a.local:3000, http://b.local ,")
        assert Settings.from_env().cors_origins == ("http://a.local:3000", "http://b.local")
