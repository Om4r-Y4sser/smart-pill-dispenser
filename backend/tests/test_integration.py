"""Integration tests: real modules wired together (no fakes except simulated hardware).

Layers exercised together:  API <-> storage <-> scheduler <-> dispensing service <-> hardware layer
                            <-> event bridge <-> WebSocket.  Hardware is either ``MockHardware`` or the REAL
                            ``MotorController``/``StepperMotor`` driving a recording ``FakeGPIO``.
No physical motor is ever activated and no medication is dispensed.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import events  # noqa: E402
import hardware  # noqa: E402
import main as app_main  # noqa: E402
from hardware.motor_controller import MotorController  # noqa: E402
from hardware.slots import FIXED_SLOTS  # noqa: E402
from scheduler import scheduler_service  # noqa: E402
from services import dispensing_service  # noqa: E402
from services.timeutil import now_cairo  # noqa: E402
from storage import json_storage  # noqa: E402

from test_api import (add_medication, add_schedule, backend, client, job_ids, receive_until,  # noqa: E402,F401
                      test_settings, use_hardware)
from test_motor_control import PINS, FakeGPIO, full_config  # noqa: E402


def current_minute() -> str:
    return now_cairo().strftime("%H:%M")


def due_schedule(client, slot=1, **overrides):
    """A schedule whose occurrence is 'now' (so the scheduler job body is allowed to dispense it)."""
    med = add_medication(client, name=f"Med {slot}", slot=slot)
    return med, add_schedule(client, med["id"], time=current_minute(), **overrides)


def real_controller(gpio=None, **per_slot):
    gpio = gpio or FakeGPIO()
    ctl = MotorController(config=full_config(per_slot), gpio=gpio, sleep=lambda s: None)
    for slot in FIXED_SLOTS:
        ctl._tracker.confirm_recovered(slot)
    return ctl, gpio


# ============================================================ scheduler -> service -> hardware
def test_scheduler_job_body_dispenses_through_service_to_the_right_motor(client, backend):
    med, sched = due_schedule(client, slot=3)
    scheduler_service._run_scheduled_dispense(sched["id"])
    logs = backend.storage.data["dose_logs"]
    assert len(logs) == 1 and logs[0]["status"] == "dispensed" and logs[0]["taken_at"] is None
    assert backend.hw.activation_log == [3]
    assert logs[0]["scheduled_at"][-6:] in ("+02:00", "+03:00")          # Africa/Cairo, not UTC/naive


def test_job_fired_twice_and_then_manually_dispenses_only_once(client, backend):
    _, sched = due_schedule(client)
    scheduler_service._run_scheduled_dispense(sched["id"])
    scheduler_service._run_scheduled_dispense(sched["id"])
    manual = client.post(f"/api/doses/dispense/{sched['id']}")
    assert manual.status_code == 409 and "already processed" in manual.json()["detail"]
    assert backend.hw.activation_log == [1] and len(backend.storage.data["dose_logs"]) == 1


def test_job_for_a_deleted_schedule_never_raises_and_removes_itself(client, backend):
    _, sched = due_schedule(client)
    json_storage.delete_item("schedules", sched["id"])                    # stored schedule vanished, job remains
    assert sched["id"] in job_ids()
    scheduler_service._run_scheduled_dispense(sched["id"])
    assert sched["id"] not in job_ids() and backend.hw.activation_log == []


def test_job_never_raises_when_storage_is_corrupt(client, backend):
    _, sched = due_schedule(client)
    json_storage.get_data_path().write_text("{broken", encoding="utf-8")
    scheduler_service._run_scheduled_dispense(sched["id"])               # must be swallowed and logged
    assert backend.hw.activation_log == []


def test_offline_hardware_fails_the_scheduled_dose_without_motion_then_retries_on_the_same_log(client, backend):
    _, sched = due_schedule(client)
    use_hardware(MotorController(config=None, sleep=lambda s: None))     # real class, not configured => offline
    scheduler_service._run_scheduled_dispense(sched["id"])
    failed = backend.storage.data["dose_logs"][0]
    assert failed["status"] == "failed" and failed["message"].startswith("Not dispensed (no motor activity)")
    mock = use_hardware(type(backend.hw)())                               # hardware reconnected
    scheduler_service._run_scheduled_dispense(sched["id"])
    logs = backend.storage.data["dose_logs"]
    assert len(logs) == 1 and logs[0]["id"] == failed["id"] and logs[0]["status"] == "dispensed"
    assert mock.activation_log == [1]


def test_scheduled_dispense_events_reach_websocket_clients(client, backend):
    _, sched = due_schedule(client, slot=2)
    with client.websocket_connect("/ws/device") as ws:
        ws.receive_json()
        worker = threading.Thread(target=scheduler_service._run_scheduled_dispense, args=(sched["id"],))
        worker.start()
        seen = receive_until(ws, "dispensing_completed")
        worker.join(5)
    assert seen[-1]["data"]["slot"] == 2 and seen[-1]["data"]["schedule_id"] == sched["id"]


# ============================================================ concurrency
def test_ten_threads_racing_for_the_same_occurrence_activate_the_motor_once(client, backend):
    _, sched = due_schedule(client)
    results = []
    threads = [threading.Thread(target=lambda: results.append(dispensing_service.dispense_medication(sched["id"])))
               for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert sum(1 for r in results if r["success"]) == 1
    assert sum(1 for r in results if r.get("code") == "duplicate") == 9
    assert backend.hw.activations == {1: 1, 2: 0, 3: 0} and len(backend.storage.data["dose_logs"]) == 1


def test_simultaneous_manual_dispenses_on_different_slots_never_overlap(client, backend):
    running = {"now": 0, "max": 0}
    guard = threading.Lock()

    def hook(slot):
        with guard:
            running["now"] += 1
            running["max"] = max(running["max"], running["now"])
        threading.Event().wait(0.05)
        with guard:
            running["now"] -= 1

    backend.hw.motion_hook = hook
    scheds = [add_schedule(client, add_medication(client, name=f"M{s}", slot=s)["id"]) for s in (1, 2, 3)]
    statuses = []
    threads = [threading.Thread(target=lambda sid=s["id"]: statuses.append(client.post(f"/api/doses/dispense/{sid}").status_code))
               for s in scheds]
    for t in threads:
        t.start()
    for t in threads:
        t.join(15)
    assert running["max"] == 1 and set(statuses) <= {200, 409} and 200 in statuses
    assert all(n <= 1 for n in backend.hw.activations.values())
    assert sum(backend.hw.activations.values()) == statuses.count(200)


# ============================================================ restart / persistence / recovery
def test_restart_reloads_persisted_schedules_without_duplicate_jobs(backend, test_settings):
    with TestClient(app_main.create_app(test_settings)) as first:
        med = add_medication(first)
        sched = add_schedule(first, med["id"])
    assert scheduler_service.get_scheduler_status()["running"] is False
    use_hardware(type(backend.hw)())                                      # shutdown forgot the hardware object
    with TestClient(app_main.create_app(test_settings)) as second:
        status = second.get("/api/device/scheduler").json()
        assert status["job_count"] == 1 and status["jobs"][0]["schedule_id"] == sched["id"]
        scheduler_service.start_scheduler()                               # idempotent
        scheduler_service.reload_schedules()
        assert second.get("/api/device/scheduler").json()["job_count"] == 1


def test_startup_recovers_interrupted_doses_and_marks_only_the_affected_slot_unknown(backend, test_settings):
    json_storage.create_item("medications", {"id": "m2", "name": "B", "description": "", "slot": 2,
                                             "quantity_per_dose": 1, "active": True, "created_at": "x"})
    json_storage.create_item("dose_logs", {"id": "d-int", "schedule_id": "s", "medication_id": "m2",
                                           "scheduled_at": "2026-11-24T08:00:00+02:00", "dispensed_at": None,
                                           "taken_at": None, "status": "dispensing", "message": ""})
    with TestClient(app_main.create_app(test_settings)) as c:
        dose = c.get("/api/doses/d-int").json()
        slots = c.get("/api/device/status").json()["slots"]
    assert dose["status"] == "failed"
    assert slots["2"]["ready"] is False and slots["1"]["ready"] is True and slots["3"]["ready"] is True


def test_data_and_slot_state_files_follow_the_spd_environment_variables(tmp_path):
    code = ("import sys; sys.path.insert(0, %r); from storage import json_storage; import hardware;"
            "print(json_storage.get_data_path()); print(hardware.get_slot_state_path())" % str(BACKEND))
    env = {**os.environ, "SPD_DATA_FILE": str(tmp_path / "mine.json"), "SPD_HARDWARE_MODE": "mock"}
    env.pop("SPD_SLOT_STATE_FILE", None)
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    lines = out.stdout.strip().splitlines()
    assert out.returncode == 0, out.stderr
    assert lines[0] == str(tmp_path / "mine.json") and lines[1] == str(tmp_path / "slot_state.json")


# ============================================================ real MotorController + FakeGPIO through the API
@pytest.mark.parametrize("slot", [1, 2, 3])
def test_api_dispense_drives_only_the_requested_slots_pins(client, backend, slot):
    ctl, gpio = real_controller()
    use_hardware(ctl)
    _, sched = due_schedule(client, slot=slot)
    response = client.post(f"/api/doses/dispense/{sched['id']}")
    assert response.status_code == 200
    body = response.json()
    assert body["verified"] is None and body["result"]["commanded_steps"] == 16 == body["result"]["executed_steps"]
    assert {pin for pin, level in gpio.writes if level == 1} <= set(PINS[slot])
    for other in set(FIXED_SLOTS) - {slot}:
        assert gpio.pins_written().isdisjoint(PINS[other])
    assert gpio.writes[-4:] == [(p, 0) for p in PINS[slot]]               # coils released


def test_real_driver_failure_surfaces_as_503_and_blocks_only_that_slot(client, backend):
    ctl, gpio = real_controller()
    use_hardware(ctl)
    _, one = due_schedule(client, slot=1)
    _, two = due_schedule(client, slot=2)
    gpio.fail_after_writes = 12
    response = client.post(f"/api/doses/dispense/{one['id']}")
    gpio.fail_after_writes = None
    assert response.status_code == 503 and "secret" not in response.text and "OSError" not in response.text
    assert backend.storage.data["dose_logs"][0]["status"] == "failed"
    status = client.get("/api/device/status").json()
    assert status["status"] == "error" and status["slots"]["1"]["ready"] is False
    assert client.post("/api/device/slots/1/recover", json={"confirm_aligned": True}).status_code == 200
    assert client.post(f"/api/doses/dispense/{two['id']}").status_code == 200


def test_api_emergency_stop_releases_every_motor_through_the_real_driver(client, backend):
    ctl, gpio = real_controller()
    use_hardware(ctl)
    ctl.dispense_slot(1, 1)
    gpio.writes.clear()
    response = client.post("/api/device/emergency-stop")
    assert response.status_code == 200 and response.json()["interrupted_slots"] == []
    assert {p for p, level in gpio.writes if level == 0} == {p for pins in PINS.values() for p in pins}
    assert all(level == 0 for _, level in gpio.writes)


def test_unconfigured_real_mode_is_offline_not_silently_mocked(client, backend, monkeypatch):
    monkeypatch.setenv("SPD_HARDWARE_MODE", "real")
    monkeypatch.delenv("SPD_HARDWARE_CONFIG", raising=False)
    hardware.reset_hardware()                                             # force lazy creation from the environment
    health = client.get("/api/device/health").json()
    assert health["device_status"] == "offline" and health["hardware_mode"] == "real"
    _, sched = due_schedule(client)
    assert client.post(f"/api/doses/dispense/{sched['id']}").status_code == 503
    assert "RPi.GPIO" not in sys.modules


def test_app_shutdown_releases_the_real_driver_outputs(backend, test_settings):
    ctl, gpio = real_controller()
    use_hardware(ctl)
    ctl.dispense_slot(2, 1)
    gpio.writes.clear()
    with TestClient(app_main.create_app(test_settings)):
        pass
    assert gpio.cleaned is True and gpio.writes and all(level == 0 for _, level in gpio.writes)


# ============================================================ architecture rules
API_FILES = ["main.py", "config.py", "events.py", "ws_manager.py"] + [f"api/{p.name}" for p in (BACKEND / "api").glob("*.py")]


def _imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, None
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                yield node.module or "", alias.name


@pytest.mark.parametrize("rel", API_FILES)
def test_api_layer_never_imports_gpio_or_hardware_drivers(rel):
    allowed_from_hardware = {"FIXED_SLOTS", "shutdown_hardware", "get_hardware_mode", "ENV_HARDWARE_MODE",
                             "HardwareConfigError"}
    for module, name in _imports(BACKEND / rel):
        assert not module.startswith(("RPi", "gpiozero", "pigpio", "smbus", "spidev")), (rel, module)
        assert not module.startswith(("hardware.motor_controller", "hardware.stepper_motor",
                                      "hardware.mock_hardware", "hardware.sensor_controller",
                                      "hardware.alert_controller")), (rel, module)
        if module == "hardware":
            assert name in allowed_from_hardware, (rel, name)             # in particular: never get_hardware


def test_gpio_is_not_imported_by_importing_the_whole_application():
    code = ("import sys; sys.path.insert(0, %r); import main; "
            "print(any(m.startswith('RPi') for m in sys.modules))" % str(BACKEND))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "SPD_HARDWARE_MODE": "mock"})
    assert out.returncode == 0 and out.stdout.strip() == "False"
