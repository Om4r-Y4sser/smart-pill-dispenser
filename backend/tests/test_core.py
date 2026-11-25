"""Core tests (storage, scheduler, dispensing service, hardware). Windows-safe, no GPIO."""
from __future__ import annotations

import json
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hardware  # noqa: E402
from hardware.alert_controller import AlertController  # noqa: E402
from hardware.mock_hardware import MockHardware  # noqa: E402
from scheduler import scheduler_service as ss  # noqa: E402
from services import dispensing_service as ds  # noqa: E402
from services.timeutil import CAIRO, now_cairo  # noqa: E402
from storage import json_storage as js  # noqa: E402


# ------------------------------------------------------------------ fixtures
@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.delenv("SPD_HARDWARE_MODE", raising=False)
    monkeypatch.delenv("SPD_HARDWARE_CONFIG", raising=False)
    js.set_data_path(tmp_path / "data.json")
    hw = MockHardware()
    hardware.set_hardware(hw)
    hardware.set_alert_controller(AlertController(simulated=True))
    ds.set_event_publisher(None)
    yield hw
    ss.shutdown_scheduler()
    ds.set_event_publisher(None)
    hardware.reset_hardware()
    js.reset_data_path()


@pytest.fixture
def hw(isolated):
    return isolated


def make_med(slot=1, active=True, quantity=1, name="Medicine A"):
    return js.create_item("medications", {
        "name": name, "description": "", "slot": slot, "quantity_per_dose": quantity,
        "active": active, "created_at": now_cairo().isoformat()})


def make_schedule(med_id, **overrides):
    schedule = {"medication_id": med_id, "time": "08:00", "days": [0, 1, 2, 3, 4, 5, 6],
                "start_date": (now_cairo().date() - timedelta(days=1)).isoformat(),
                "end_date": None, "enabled": True}
    schedule.update(overrides)
    return js.create_item("schedules", schedule)


def setup_dose(**med_kwargs):
    med = make_med(**med_kwargs)
    return med, make_schedule(med["id"])


def logs():
    return js.get_all("dose_logs")


# ------------------------------------------------------------------- storage
def test_missing_file_is_initialized(tmp_path):
    assert not (tmp_path / "data.json").exists()
    assert js.load_data() == js.default_data()
    assert (tmp_path / "data.json").exists()


def test_load_valid_json(tmp_path):
    data = js.default_data()
    data["medications"].append({"id": "m1", "name": "X"})
    (tmp_path / "data.json").write_text(json.dumps(data), encoding="utf-8")
    assert js.load_data()["medications"][0]["id"] == "m1"


def test_corrupted_json_is_reported_and_preserved(tmp_path):
    path = tmp_path / "data.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(js.StorageCorruptedError):
        js.load_data()
    assert path.read_text(encoding="utf-8") == "{not json"  # untouched
    assert list(tmp_path.glob("data.json.corrupt-*"))  # copy preserved


def test_invalid_structure_rejected(tmp_path):
    (tmp_path / "data.json").write_text(json.dumps({"medications": []}), encoding="utf-8")
    with pytest.raises(js.StorageCorruptedError):
        js.load_data()


def test_medication_crud():
    created = js.create_item("medications", {"name": "A", "slot": 1})
    assert created["id"]
    assert js.get_by_id("medications", created["id"])["name"] == "A"
    updated = js.update_item("medications", created["id"], {"name": "B", "id": "hacked"})
    assert updated["name"] == "B" and updated["id"] == created["id"]
    assert js.update_item("medications", "nope", {"name": "C"}) is None
    assert js.delete_item("medications", created["id"]) is True
    assert js.delete_item("medications", created["id"]) is False
    assert js.get_by_id("medications", created["id"]) is None


def test_keeps_existing_id_and_rejects_duplicates():
    js.create_item("schedules", {"id": "s1"})
    with pytest.raises(ValueError):
        js.create_item("schedules", {"id": "s1"})
    assert js.create_item("dose_logs", {"id": "d1"})["id"] == "d1"


def test_invalid_collection():
    for call in (lambda: js.get_all("device"), lambda: js.get_by_id("x", "1"),
                 lambda: js.create_item("nope", {}), lambda: js.delete_item("device", "1")):
        with pytest.raises(js.InvalidCollectionError):
            call()


def test_failed_write_preserves_existing_data(tmp_path):
    js.create_item("medications", {"id": "keep", "name": "A"})
    before = (tmp_path / "data.json").read_text(encoding="utf-8")
    with pytest.raises(TypeError):
        js.create_item("medications", {"id": "bad", "x": object()})
    assert (tmp_path / "data.json").read_text(encoding="utf-8") == before
    assert not list(tmp_path.glob("*.tmp"))


def test_concurrent_creates_are_thread_safe():
    def worker(n):
        for i in range(10):
            js.create_item("dose_logs", {"id": f"{n}-{i}"})
    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(js.get_all("dose_logs")) == 80


def test_device_helpers():
    assert js.get_device()["status"] == "idle"
    assert js.update_device({"status": "moving", "current_slot": 2})["current_slot"] == 2
    with pytest.raises(ValueError):
        js.update_device({"status": "exploded"})
    assert isinstance(js.load_data()["device"], dict)


# ----------------------------------------------------------------- scheduler
def test_start_and_shutdown_single_instance():
    ss.start_scheduler()
    first = ss._scheduler
    assert ss.get_scheduler_status()["running"] is True
    ss.start_scheduler()
    assert ss._scheduler is first
    ss.shutdown_scheduler()
    assert ss.get_scheduler_status()["running"] is False
    ss.shutdown_scheduler()  # idempotent


def test_register_update_remove_and_stable_job_id():
    med = make_med()
    sched = make_schedule(med["id"])
    assert ss.register_schedule(sched) is True
    assert ss.register_schedule(sched) is True  # no duplicate
    status = ss.get_scheduler_status()
    assert status["job_count"] == 1
    assert status["jobs"][0]["job_id"] == f"schedule:{sched['id']}"
    changed = js.update_item("schedules", sched["id"], {"time": "09:30"})
    assert ss.update_schedule(changed) is True
    assert ss.get_scheduler_status()["job_count"] == 1
    assert "hour='9'" in ss.get_scheduler_status()["jobs"][0]["trigger"]
    ss.remove_schedule(sched["id"])
    ss.remove_schedule(sched["id"])  # absent: must not crash
    assert ss.get_scheduler_status()["job_count"] == 0


def test_disabled_and_invalid_not_registered():
    med = make_med()
    assert ss.register_schedule(make_schedule(med["id"], enabled=False)) is False
    assert ss.register_schedule(make_schedule("missing-med")) is False
    assert ss.register_schedule(make_schedule(med["id"], time="25:99")) is False
    assert ss.register_schedule(make_schedule(med["id"], days=[])) is False
    assert ss.register_schedule(make_schedule(med["id"], days=[7])) is False
    expired = (now_cairo().date() - timedelta(days=1)).isoformat()
    assert ss.register_schedule(make_schedule(med["id"], end_date=expired)) is False
    assert ss.get_scheduler_status()["job_count"] == 0


def test_update_to_disabled_removes_job():
    med = make_med()
    sched = make_schedule(med["id"])
    ss.register_schedule(sched)
    ss.update_schedule({**sched, "enabled": False})
    assert ss.get_scheduler_status()["job_count"] == 0


def test_reload_uses_storage_and_removes_stale_jobs():
    med = make_med()
    good = make_schedule(med["id"])
    make_schedule(med["id"], enabled=False)
    stale = {**good, "id": "stale-id"}
    ss.register_schedule(js.create_item("schedules", stale))
    js.delete_item("schedules", "stale-id")
    summary = ss.reload_schedules()
    assert summary["registered"] == [good["id"]]
    assert summary["removed"] == ["schedule:stale-id"]
    ss.reload_schedules()
    assert ss.get_scheduler_status()["job_count"] == 1


def test_start_scheduler_loads_saved_schedules():
    med = make_med()
    make_schedule(med["id"])
    ss.start_scheduler()
    status = ss.get_scheduler_status()
    assert status["job_count"] == 1 and status["jobs"][0]["next_run_time"] is not None


def test_weekday_cairo_tz_and_no_catch_up():
    med = make_med()
    sched = make_schedule(med["id"], days=[0], start_date="2026-01-01")  # Monday only
    ss.register_schedule(sched)
    job = ss._get_scheduler().get_job(f"schedule:{sched['id']}")
    assert str(job.trigger.timezone) == "Africa/Cairo"
    # Restart at 12:00 on Wed 2026-06-10: 08:00 that day is NOT fired; next is Monday 08:00
    now = datetime(2026, 6, 10, 12, 0, tzinfo=CAIRO)
    nxt = job.trigger.get_next_fire_time(None, now)
    assert nxt == datetime(2026, 6, 15, 8, 0, tzinfo=CAIRO) and nxt.weekday() == 0
    assert job.misfire_grace_time <= 60 and job.coalesce is True and job.max_instances == 1


def test_date_range_in_trigger():
    med = make_med()
    future_start = (now_cairo().date() + timedelta(days=10)).isoformat()
    sched = make_schedule(med["id"], start_date=future_start)
    ss.register_schedule(sched)
    job = ss._get_scheduler().get_job(f"schedule:{sched['id']}")
    first = job.trigger.get_next_fire_time(None, now_cairo())
    assert first.date().isoformat() == future_start


def test_job_passes_scheduled_occurrence(monkeypatch):
    med, sched = setup_dose()
    seen = {}
    monkeypatch.setattr(ds, "dispense_medication",
                        lambda sid, scheduled_at=None: seen.update(sid=sid, at=scheduled_at) or {"success": True})
    ss._run_scheduled_dispense(sched["id"])
    assert seen["sid"] == sched["id"]
    assert seen["at"].tzinfo is not None and (seen["at"].hour, seen["at"].minute) == (8, 0)


def test_job_for_unknown_schedule_does_not_crash():
    ss._run_scheduled_dispense("does-not-exist")


# ------------------------------------------------------------ dispensing flow
def test_successful_dispensing(hw):
    med, sched = setup_dose(slot=3, quantity=2)
    events = []
    ds.set_event_publisher(lambda e, d: events.append(e))
    result = ds.dispense_medication(sched["id"], now_cairo())
    assert result["success"] is True and result["status"] == "dispensed"
    dose = js.get_by_id("dose_logs", result["dose_id"])
    assert dose["status"] == "dispensed" and dose["dispensed_at"] and dose["taken_at"] is None
    device = js.get_device()
    assert device["status"] == "idle" and device["current_slot"] == 3 and device["last_operation"]
    assert ("dispense_slot", (3, 2)) in hw.calls
    assert hw.activation_log == [3] and hw.activations == {1: 0, 2: 0, 3: 1}  # only slot 3's motor ran
    assert result["verified"] is None and result["verification"] == "none"  # no pill sensor: unverified
    assert "NOT verified" in result["message"] and dose["message"] == result["message"]
    assert "dispensing_started" in events and "dispensing_completed" in events
    assert ds.get_device_status()["status"] == "idle"


def test_motor_failure_is_not_reported_as_dispensed(hw):
    # replaces test_failed_movement (shared-carousel move_fails): a slot motor fails mid-cycle
    hw.simulate(motor_fails=True)
    _, sched = setup_dose()
    result = ds.dispense_medication(sched["id"], now_cairo())
    assert result["success"] is False and result["status"] == "failed" and result["code"] == "hardware_failure"
    assert hw.count_calls("stop") >= 1
    assert logs()[0]["status"] == "failed" and logs()[0]["message"] and logs()[0]["dispensed_at"] is None
    assert js.get_device()["status"] == "error"
    assert hw.is_slot_ready(1)[0] is False  # position unknown until THIS slot is recovered


def test_unknown_slot_position_refuses_without_motion(hw):
    # replaces test_position_not_reached_never_dispenses (no position sensor exists in the real design)
    _, sched = setup_dose()
    hw.mark_slot_unknown(1, "test")
    result = ds.dispense_medication(sched["id"], now_cairo())
    assert result["success"] is False and result["code"] == "slot_not_ready"
    assert hw.count_calls("dispense_slot") == 0 and hw.activation_log == []
    assert logs()[0]["status"] == "failed" and logs()[0]["message"].startswith(ds.NO_MOTION_PREFIX)
    assert js.get_device()["status"] == "error"


@pytest.mark.parametrize("flag", ["motor_fails", "interrupted"])
def test_failed_dispensing_is_not_marked_dispensed(hw, flag):
    hw.simulate(**{flag: True})
    _, sched = setup_dose()
    result = ds.dispense_medication(sched["id"], now_cairo())
    assert result["success"] is False and result["status"] == "failed"
    dose = logs()[0]
    assert dose["status"] == "failed" and dose["dispensed_at"] is None
    assert js.get_device()["status"] == "error"


def test_hardware_exception_fails_safely(hw):
    def boom(slot, quantity):
        raise RuntimeError("driver exploded /home/pi/secret")
    hw.dispense_slot = boom
    _, sched = setup_dose()
    result = ds.dispense_medication(sched["id"], now_cairo())
    # changed from the original (which echoed the exception text): internal details must not reach clients
    assert result["success"] is False and "driver exploded" not in result["message"]
    assert "see server log" in result["message"] and "/home/pi" not in result["message"]
    assert logs()[0]["status"] == "failed" and hw.is_slot_ready(1)[0] is False


def test_validation_failures_do_not_touch_hardware(hw):
    med = make_med(active=False)
    inactive = make_schedule(med["id"])
    active_med = make_med()
    disabled = make_schedule(active_med["id"], enabled=False)
    wrong_day = make_schedule(active_med["id"], days=[(now_cairo().weekday() + 1) % 7])
    expired = make_schedule(active_med["id"], end_date=(now_cairo().date() - timedelta(days=1)).isoformat())
    for sid in ("missing", inactive["id"], disabled["id"], wrong_day["id"], expired["id"]):
        result = ds.dispense_medication(sid, now_cairo())
        assert result["success"] is False and result["status"] == "failed" and result["message"]
    assert hw.calls == [] and logs() == []


def test_invalid_scheduled_at_rejected(hw):
    _, sched = setup_dose()
    assert ds.dispense_medication(sched["id"], "not-a-date")["success"] is False
    assert hw.calls == []


def test_overdue_occurrence_is_recorded_missed_not_dispensed(hw):
    _, sched = setup_dose()
    old = now_cairo() - timedelta(hours=4)  # device was off; restart at "12:00" for an 08:00 dose
    result = ds.dispense_medication(sched["id"], old)
    assert result["success"] is False and result["status"] == "missed"
    assert hw.calls == [] and logs()[0]["status"] == "missed"
    assert ds.dispense_medication(sched["id"], old)["duplicate"] is True  # still not dispensed


def test_future_occurrence_rejected(hw):
    _, sched = setup_dose()
    assert ds.dispense_medication(sched["id"], now_cairo() + timedelta(hours=3))["success"] is False
    assert hw.calls == []


def test_duplicate_occurrence_not_dispensed_twice(hw):
    _, sched = setup_dose()
    at = now_cairo()
    first = ds.dispense_medication(sched["id"], at)
    second = ds.dispense_medication(sched["id"], at.replace(second=17))  # same minute -> same occurrence
    assert first["success"] is True
    assert second["success"] is False and second["duplicate"] is True
    assert second["dose_id"] == first["dose_id"] and second["status"] == "dispensed"
    assert hw.count_calls("dispense_slot") == 1 and len(logs()) == 1


def test_duplicate_after_failure_and_taken_blocked(hw):
    _, sched = setup_dose()
    at = now_cairo()
    hw.simulate(motor_fails=True)
    assert ds.dispense_medication(sched["id"], at)["success"] is False
    hw.reset_failures()
    assert ds.dispense_medication(sched["id"], at)["duplicate"] is True
    assert hw.count_calls("dispense_slot") == 1


def test_manual_request_without_scheduled_at_is_idempotent_per_day(hw):
    _, sched = setup_dose()
    assert ds.dispense_medication(sched["id"])["success"] is True
    assert ds.dispense_medication(sched["id"])["duplicate"] is True
    assert hw.count_calls("dispense_slot") == 1


def test_concurrent_calls_dispense_once(hw):
    _, sched = setup_dose()
    at = now_cairo()
    results = []
    threads = [threading.Thread(target=lambda: results.append(ds.dispense_medication(sched["id"], at)))
               for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(1 for r in results if r["success"]) == 1
    assert hw.count_calls("dispense_slot") == 1 and hw.activation_log == [1]
    assert len(logs()) == 1


# --------------------------------------------------------------- confirmation
def test_confirm_dose_taken_flow(hw):
    _, sched = setup_dose()
    events = []
    ds.set_event_publisher(lambda e, d: events.append((e, d)))
    dose_id = ds.dispense_medication(sched["id"], now_cairo())["dose_id"]
    assert js.get_by_id("dose_logs", dose_id)["taken_at"] is None  # not automatic
    result = ds.confirm_dose_taken(dose_id)
    assert result["success"] is True and result["status"] == "taken"
    stored = js.get_by_id("dose_logs", dose_id)
    assert stored["status"] == "taken" and datetime.fromisoformat(stored["taken_at"]).tzinfo is not None
    assert any(e == "dose_taken" for e, _ in events)
    assert ds.confirm_dose_taken(dose_id)["success"] is False  # cannot confirm twice


def test_confirm_rejects_non_dispensed_and_unknown():
    for status in ("pending", "dispensing", "failed", "missed"):
        dose = js.create_item("dose_logs", {"status": status, "taken_at": None})
        result = ds.confirm_dose_taken(dose["id"])
        assert result["success"] is False
        assert js.get_by_id("dose_logs", dose["id"])["taken_at"] is None
    missing = ds.confirm_dose_taken("nope")
    assert missing["success"] is False and "not found" in missing["message"]


# ------------------------------------------------------------- event publishing
def test_events_published_with_callback(hw):
    _, sched = setup_dose()
    events = []
    ds.set_event_publisher(lambda e, d: events.append((e, d)))
    ds.dispense_medication(sched["id"], now_cairo())
    names = [e for e, _ in events]
    assert names[0] in ("device_status_changed", "dispensing_started")
    assert {"dispensing_started", "device_status_changed", "dispensing_completed"} <= set(names)
    completed = [d for e, d in events if e == "dispensing_completed"][0]
    assert completed["status"] == "dispensed" and completed["dose_id"]


def test_failure_events(hw):
    hw.simulate(motor_fails=True)
    _, sched = setup_dose()
    events = []
    ds.set_event_publisher(lambda e, d: events.append(e))
    ds.dispense_medication(sched["id"], now_cairo())
    assert "dispensing_failed" in events and "sensor_alert" in events


def test_works_without_callback(hw):
    _, sched = setup_dose()
    ds.set_event_publisher(None)
    assert ds.dispense_medication(sched["id"], now_cairo())["success"] is True


def test_callback_errors_do_not_crash_workflow(hw):
    _, sched = setup_dose()

    def bad(event, data):
        raise RuntimeError("websocket closed")
    ds.set_event_publisher(bad)
    assert ds.dispense_medication(sched["id"], now_cairo())["success"] is True


# ------------------------------------------------------- device status / recovery
def test_real_mode_unconfigured_fails_safely(monkeypatch):
    monkeypatch.setenv("SPD_HARDWARE_MODE", "real")
    hardware.reset_hardware()
    _, sched = setup_dose()
    status = ds.get_device_status()
    assert status["status"] == "offline" and status["operational"] is False
    assert status["hardware_mode"] == "real" and status["hardware"]["configured"] is False
    result = ds.dispense_medication(sched["id"], now_cairo())
    assert result["success"] is False
    assert logs()[0]["status"] == "failed" and js.get_device()["status"] == "error"
    assert "RPi" not in sys.modules and "RPi.GPIO" not in sys.modules


def test_invalid_mode_is_reported(monkeypatch):
    monkeypatch.setenv("SPD_HARDWARE_MODE", "banana")
    hardware.reset_hardware()
    _, sched = setup_dose()
    assert ds.dispense_medication(sched["id"], now_cairo())["success"] is False
    assert ds.get_device_status()["status"] == "offline"


def test_device_status_reflects_hardware_error(hw):
    _, sched = setup_dose()
    hw.simulate(hardware_error=True)
    ds.dispense_medication(sched["id"], now_cairo())
    assert ds.get_device_status()["status"] == "error"


def test_recover_interrupted_operations_never_redispenses(hw):
    dose = js.create_item("dose_logs", {"status": "dispensing", "schedule_id": "s", "message": ""})
    js.update_device({"status": "dispensing"})
    assert ds.recover_interrupted_operations() == 1
    assert js.get_by_id("dose_logs", dose["id"])["status"] == "failed"
    assert js.get_device()["status"] == "error" and hw.calls == []


# ------------------------------------------------------------------- hardware
# The old shared-carousel MockHardware tests were replaced by tests/test_hardware_sim.py.


def test_default_mode_is_mock_and_gpio_not_imported():
    hardware.reset_hardware()
    assert hardware.get_hardware_mode() == "mock"
    assert hardware.get_hardware().mode == "mock"
    assert hardware.get_alert_controller().get_state()["simulated"] is True
    assert "RPi" not in sys.modules


def test_alert_controller_simulated_and_unconfigured():
    sim = AlertController(simulated=True)
    assert sim.error("x") is True and sim.get_state()["leds"]["error"] is True
    assert sim.dispensing_complete() is True and sim.get_state()["leds"] == {"ok": True, "warning": False, "error": False}
    assert sim.clear() is True and not any(sim.get_state()["leds"].values())
    real = AlertController(config=None)
    assert real.error("x") is False and real.get_state()["configured"] is False


# The old shared-carousel MotorController/FakeGPIO tests were replaced by tests/test_motor_control.py.


# ------------------------------------------------------------------------------
# Phase 2: THREE fixed slots, THREE independent motors, stop, recovery, open loop
# ------------------------------------------------------------------------------
def test_each_slot_activates_only_its_own_motor(hw):
    meds = {slot: make_med(slot=slot, name=f"Med{slot}") for slot in (1, 2, 3)}
    for slot in (1, 2, 3):
        before = dict(hw.activations)
        sched = make_schedule(meds[slot]["id"])
        result = ds.dispense_medication(sched["id"], now_cairo())
        assert result["success"] is True and result["slot"] == slot
        after = hw.activations
        assert after[slot] == before[slot] + 1
        assert all(after[other] == before[other] for other in (1, 2, 3) if other != slot)
        assert hw.activation_log[-1] == slot
    assert hw.activation_log == [1, 2, 3]
    assert [c for c in hw.calls if c[0] == "dispense_slot"] == [("dispense_slot", (s, 1)) for s in (1, 2, 3)]


def test_quantity_is_the_number_of_revolutions_of_that_slot(hw):
    _, sched = setup_dose(slot=2, quantity=3)
    result = ds.dispense_medication(sched["id"], now_cairo())
    assert ("dispense_slot", (2, 3)) in hw.calls
    assert result["commanded_steps"] == 3 * hw.steps_per_revolution and result["executed_steps"] == result["commanded_steps"]


@pytest.mark.parametrize("bad_slot", [0, 4, -1, 99])
def test_medication_slot_outside_the_three_fixed_slots_is_rejected(hw, bad_slot):
    _, sched = setup_dose(slot=bad_slot)
    result = ds.dispense_medication(sched["id"], now_cairo())
    assert result["success"] is False and result["code"] == "validation"
    assert hw.calls == [] and logs() == []


def test_success_is_reported_unverified_without_pill_sensor(hw):
    _, sched = setup_dose()
    result = ds.dispense_medication(sched["id"], now_cairo())
    assert result["verified"] is None and result["verification"] == "none" and result["code"] == "dispensed"
    assert "NOT verified" in result["message"]
    assert js.get_by_id("dose_logs", result["dose_id"])["taken_at"] is None


def test_pill_sensor_confirmation_and_missing_pill(hw):
    hardware.set_hardware(MockHardware(pill_sensor=True))
    _, sched = setup_dose()
    ok = ds.dispense_medication(sched["id"], now_cairo())
    assert ok["success"] is True and ok["verified"] is True and ok["verification"] == "sensor"
    hw2 = MockHardware(pill_sensor=True, failures=None)
    hw2.simulate(pill_not_detected=True)
    hardware.set_hardware(hw2)
    _, sched2 = setup_dose(slot=2)
    bad = ds.dispense_medication(sched2["id"], now_cairo())
    assert bad["success"] is False and bad["code"] == "pill_not_detected"
    assert js.get_by_id("dose_logs", bad["dose_id"])["status"] == "failed"
    assert hw2.is_slot_ready(2)[0] is True  # the cycle itself completed: position assumed at rest


def test_emergency_stop_mid_cycle_marks_only_that_slot_unknown_and_blocks_it(hw):
    med2, sched2 = setup_dose(slot=2)
    med3 = make_med(slot=3, name="Other")
    events, stops = [], []
    ds.set_event_publisher(lambda e, d: events.append((e, d)))
    hw.motion_hook = lambda slot: stops.append(ds.emergency_stop())
    result = ds.dispense_medication(sched2["id"], now_cairo())
    hw.motion_hook = None
    assert result["success"] is False and result["code"] == "interrupted"
    assert stops[0]["success"] is True and stops[0]["interrupted_slots"] == [2]
    assert "not a certified" in stops[0]["note"].lower() or "NOT a certified" in stops[0]["note"]
    assert js.get_by_id("dose_logs", result["dose_id"])["status"] == "failed"
    device = js.get_device()
    assert device["status"] == "error" and device["current_slot"] == 2
    names = [e for e, _ in events]
    assert "dispensing_failed" in names and "sensor_alert" in names
    assert any(e == "device_status_changed" and d.get("reason") == "emergency_stop" for e, d in events)
    # the interrupted slot can NOT resume automatically ...
    assert hw.is_slot_ready(2)[0] is False
    again = ds.dispense_medication(make_schedule(med2["id"])["id"], now_cairo())
    assert again["code"] == "slot_not_ready" and hw.activations[2] == 1
    # ... but the other slots are unaffected
    other = ds.dispense_medication(make_schedule(med3["id"])["id"], now_cairo())
    assert other["success"] is True and hw.activations[3] == 1


def test_emergency_stop_when_idle_and_when_hardware_fails(hw, monkeypatch):
    out = ds.emergency_stop()
    assert out["success"] is True and out["interrupted_slots"] == [] and "No motor was running" in out["message"]
    assert js.get_device()["status"] == "idle"
    monkeypatch.setattr(hw, "stop", lambda: (_ for _ in ()).throw(RuntimeError("driver gone")))
    failed = ds.emergency_stop()
    assert failed["success"] is False and failed["code"] == "stop_failed" and "driver gone" not in failed["message"]


def test_slot_recovery_needs_confirmation_and_is_per_slot(hw):
    hw.mark_slot_unknown(1, "test")
    hw.mark_slot_unknown(2, "test")
    assert ds.recover_slot(1, False)["code"] == "confirmation_required"
    assert ds.recover_slot(7, True)["code"] == "invalid_slot"
    assert hw.is_slot_ready(1)[0] is False
    done = ds.recover_slot(1, True, "aligned by hand")
    assert done["success"] is True and done["verified"] is False and "Operator-attested" in done["note"]
    assert hw.is_slot_ready(1)[0] is True and hw.is_slot_ready(2)[0] is False  # slot 2 untouched
    assert ds.get_device_status()["status"] == "error"          # slot 2 still needs attention
    assert ds.recover_slot(2, True)["success"] is True
    assert ds.get_device_status()["status"] == "idle"


def test_failure_without_motor_activity_can_be_retried_on_the_same_log(hw):
    _, sched = setup_dose()
    at = now_cairo()
    hw.mark_slot_unknown(1, "never aligned")
    first = ds.dispense_medication(sched["id"], at)
    assert first["success"] is False and first["code"] == "slot_not_ready" and hw.activation_log == []
    assert ds.recover_slot(1, True)["success"] is True
    second = ds.dispense_medication(sched["id"], at)
    assert second["success"] is True and second["dose_id"] == first["dose_id"]
    assert len(logs()) == 1 and logs()[0]["status"] == "dispensed" and hw.activation_log == [1]
    assert ds.dispense_medication(sched["id"], at)["duplicate"] is True  # now protected again


def test_restart_recovery_marks_only_the_interrupted_slot_unknown(hw):
    med2 = make_med(slot=2, name="B")
    med3 = make_med(slot=3, name="C")
    js.create_item("dose_logs", {"status": "dispensing", "schedule_id": "s", "medication_id": med2["id"], "message": ""})
    js.create_item("dose_logs", {"status": "pending", "schedule_id": "s2", "medication_id": med3["id"], "message": ""})
    assert ds.recover_interrupted_operations() == 2
    assert [hw.is_slot_ready(s)[0] for s in (1, 2, 3)] == [True, False, True]
    assert hw.calls == []  # never re-dispenses, never moves a motor
    assert {log["status"] for log in logs()} == {"failed"}


def test_device_status_exposes_per_slot_state_and_open_loop_basis(hw):
    hw.mark_slot_unknown(3, "test")
    status = ds.get_device_status()
    assert status["status"] == "error" and status["operational"] is False
    assert status["slots"][3]["ready"] is False and status["slots"][1]["ready"] is True
    assert "open-loop" in status["hardware"]["position_basis"] and status["hardware"]["position_feedback"] is False
