# FINAL INTEGRATION REPORT — Smart Pill Dispenser (Phase 2)

Date: 2026-11-25 · Scope: Developer 1 (API) + Developer 2 (core), integrated for **three fixed slots with three independent 28BYJ-48/ULN2003 motors**.

**Bottom line:** all automated checks pass (372/372, stable over repeated runs, plus a live uvicorn smoke test in mock mode). **Nothing has been verified on physical hardware**; see §F and `HARDWARE.md`.

---

## A. Files

Backup of both originals + reports (verified, 31 files, SHA-256 manifest): `smart-pill-dispenser_backup_original/` — never modified (re-verified after all changes).

| Status | Files |
|---|---|
| **New** | `backend/hardware/stepper_motor.py`, `slots.py`, `calibrate.py`, `hardware_config.example.json`; `backend/tests/test_motor_control.py`, `test_hardware_sim.py`, `test_integration.py`; `HARDWARE.md`, `README.md`, `requirements-pi.txt`, `.gitignore`, this report; empty-docstring `__init__.py` in `scheduler/`, `services/`, `storage/` |
| **Rewritten / modified** | `backend/hardware/__init__.py`, `motor_controller.py`, `mock_hardware.py`, `sensor_controller.py`; `backend/services/dispensing_service.py`; `backend/main.py`, `config.py`, `api/common.py`, `api/device.py`, `api/doses.py`, `api/medications.py`, `api/schedules.py`; `backend/tests/test_core.py` (adapted in place), `backend/tests/test_api.py` (rewritten against real modules); `INTEGRATION_AUDIT_REPORT.md` (+addendum), `INTEGRATION_REPORT.md` (+superseded notice) |
| **Unchanged (Developer 2)** | `storage/json_storage.py`, `storage/data.json`, `scheduler/scheduler_service.py`, `services/timeutil.py`, `hardware/alert_controller.py` |
| **Unchanged (Developer 1)** | `events.py`, `ws_manager.py`, `api/__init__.py`, `requirements.txt`, `pytest.ini` |

## B. Hardware architecture

* Slot 1 Panadol / 2 Augmentin / 3 Pectol; each: own mechanism, own motor, own ULN2003. No shared carousel; slot numbers outside 1–3 are rejected (API 422, service refuses, mock/real controller refuse).
* `StepperMotor` (one class, 3 instances) → `MotorController` (bank, one motor at a time, per-slot readiness) ← `dispensing_service` (authoritative) ← API (never imports GPIO/drivers; enforced by an AST test).
* **GPIO mapping:** *none supplied and none invented.* `hardware_config.example.json` has every pin `null`; the controller rejects it as-is. Pins must be unique across motors/sensors/alerts.
* **Step sequences:** full `1100,0110,0011,1001`; half `1000,1100,0100,0110,0010,0011,0001,1001` (IN1..IN4, active-high). Steps counted, not timed. `steps_per_revolution`, `step_delay_s`, mode, direction are configuration (2048/4096 nominal only).
* **Calibration:** per motor, `python -m hardware.calibrate --slot N --steps S --yes-rotate` (real mode only), then `calibrated: true`; uncalibrated motors never dispense.
* **Position model:** commanded vs assumed (ready / position_unknown / in_progress, persisted atomically, `in_progress` at restart ⇒ unknown) vs verified (never, without a pill sensor). Results carry `verified: null`.
* **Recovery:** per slot, operator-attested (`verified: false`), only that slot; no shared recovery.
* **Power assumptions:** external 5 V supply, common ground, only one motor energised at a time — unverified (see `HARDWARE.md` §7).
* **Emergency stop:** `emergency_stop()` in the service → hardware abstraction → releases all motors, marks the interrupted slot unknown, updates device status, publishes `device_status_changed` (`reason: "emergency_stop"`). **Software stop only; not certified or safety-rated.** It deliberately does not wait for the dispense lock.
* `shutdown_hardware()` runs at app shutdown (also if scheduler start fails): `stop()` + `cleanup()` (all outputs LOW, GPIO released).

## C. Contract results (decisions)

| ID | Result |
|---|---|
| D-1 | API reads the core's `success` field. 404 not_found · 409 duplicate/missed/validation/slot_not_ready/invalid_state · 503 hardware_unavailable/hardware_failure/interrupted/pill_not_detected · 200 only on success. Unknown failure codes never yield 200. Tested for every code. |
| D-2 | `SPD_*` = hardware/storage (core), `PILL_*` = API only; `Settings.hardware_mode` is read from the core's parser; stray `PILL_HARDWARE_MODE` is ignored (tested). |
| D-3 | `emergency_stop()` implemented as above (replaces the former 501). |
| D-4 | Controlled per-slot recovery; no resume while unknown/interrupted/uncalibrated/unreadable state. |
| D-5 | Enabled schedule with past `end_date` → 422 (create/update/toggle); scheduler exception **or `False`** ⇒ 500 + storage rollback + resync. |
| D-6 | Africa/Cairo only, single definition (`services.timeutil.TIMEZONE_NAME`); timestamps in the API/data carry the Cairo offset (WebSocket envelope timestamp is UTC ISO). |
| D-7 | Core publisher wired to `events.publish_event` → `ws_manager` (lifespan); D2 payloads preserved (§E). |
| D-8 | Manual dispense: enabled schedule, active medication, today's weekday and start/end dates, duplicate protection by (schedule, minute occurrence). Manual dispense uses today's occurrence at the schedule time with no early/late window. |

**Behavioural changes to know about (deliberate):** a device in `error` no longer blocks all manual dispenses — only the affected slot refuses (409), other slots work; every slot starts `position_unknown` in real mode until recovered; a failure *with* motor motion is never retried automatically on the same occurrence (duplicate 409), a failure *without* motion is retried on the same dose log.

## D. Tests (actual results)

Run on 2026-11-25: `pytest` from project root and from `backend/`: **372 passed, 0 failed** (3 repeated runs identical, ~8 s). One benign FastAPI/TestClient deprecation warning.

| Category | File | Tests | Result |
|---|---|---|---|
| Unit / core workflow (storage, scheduler, service, per-slot logic) | `test_core.py` | 60 | 60 passed |
| Motor control (real driver vs FakeGPIO: sequences, counts, pins, stop, persistence, config validation) | `test_motor_control.py` | 66 | 66 passed |
| Hardware simulation (MockHardware, per-slot failure injection, concurrency) | `test_hardware_sim.py` | 28 | 28 passed |
| API (real storage + real scheduler + MockHardware, WebSocket, config, lifecycle) | `test_api.py` | 189 | 189 passed |
| Integration (scheduler→service→hardware, real driver through the API, concurrency, restart/recovery, architecture rules) | `test_integration.py` | 29 | 29 passed |
| **Total** | | **372** | **372 passed** |

Live smoke test (real `uvicorn`, 1 worker, temp data file, mock mode): health ok; slot 4 → 422; past `end_date` → 422; dispense 200 `dispensed`, `verified: null`; WebSocket received `device_status_changed, dispensing_started, device_status_changed, dispensing_completed`; second dispense 409; confirm → `taken`; emergency stop 200; 1 scheduler job; no errors in the server log; clean shutdown.

**Test changes (nothing weakened silently):**
* `test_core.py`: 7 carousel-specific tests replaced by per-slot equivalents; 14 new Phase-2 tests; the hardware-exception test now also asserts no exception text leaks.
* `test_api.py`: the in-memory fakes were replaced by real modules. Expectations changed only where the approved design changed: emergency stop 501 → 200; "no slot limit" → slots 1–3 only; device `error` no longer blocks manual dispense; `UNVERIFIED` wording replaces "NOT marked as taken"; fake-service assertions replaced by assertions on real storage/scheduler/hardware state. Many new tests added (D-1 code mapping, D-5, recovery, events).
* The earlier 126 + 53 passing counts were **not** used as proof of integration.

## E. Frontend contract (events and endpoints)

WebSocket `/ws/device`. Envelope: `{"event": str, "data": {...}, "timestamp": UTC ISO}`. On connect: `connected`; text `ping` → `pong`.

| Event | `data` |
|---|---|
| `dispensing_started` | `dose_id, schedule_id, medication_id, scheduled_at, timestamp, status:"dispensing", slot` |
| `dispensing_completed` | same + `status:"dispensed", dispensed_at, slot, verified (null/true), verification ("none"/"sensor"), commanded_steps, executed_steps` |
| `dispensing_failed` | same base + `status:"failed", message, slot` |
| `sensor_alert` | base + `message, slot` |
| `dose_taken` | `dose_id, schedule_id, medication_id, status:"taken", taken_at, scheduled_at, timestamp` |
| `device_status_changed` | `device:{status,current_slot,last_operation,…}, timestamp`; plus `reason:"emergency_stop", interrupted_slots` or `reason:"slot_recovered", slot` when applicable |

Order for a successful dispense (observed): `device_status_changed → dispensing_started → device_status_changed → dispensing_completed`. `dispensed` means "commanded cycle completed", never "pill released" or "taken".

Endpoints: `GET/POST /api/medications`, `GET/PUT/DELETE /api/medications/{id}`; `GET/POST /api/schedules`, `GET/PUT/DELETE /api/schedules/{id}`, `PATCH /api/schedules/{id}/toggle`; `GET /api/doses`, `GET /api/doses/{id}`, `POST /api/doses/dispense/{schedule_id}`, `POST /api/doses/{id}/confirm`; `GET /api/device/status|scheduler|health`, `POST /api/device/emergency-stop`, `POST /api/device/slots/{slot}/recover` (`{"confirm_aligned": true, "note": ""}`).
Device `status` response adds `slots: {"1":{ready,state,reason,…},…}`; `health` adds `slots_ready`, `hardware_mode`, and an honest note.

## F. Hardware limitations and physical verification status

**Not verified on real hardware:** pin wiring, motor rotation, calibration, direction, one-pill-per-revolution, stop behaviour on a real Pi, power supply adequacy, thermal behaviour, restart mid-cycle (checklist in `HARDWARE.md` §8 — **none ticked**). Automated tests use `MockHardware` and a recording `FakeGPIO`; no real motor was activated and no medication dispensed.
Known design limits: open-loop (no encoders), no pill sensor ⇒ pill release is never verified, one dispense at a time, single process (exactly one uvicorn worker), no API authentication, JSON storage, software stop is not a safety function. `RPi.GPIO` path is untested on a Pi.
Mismatch check: the carousel-vs-independent-motor mismatch was pre-approved for adaptation; no unresolved mechanical/electrical mismatch required stopping. GPIO assignments are an open item for the integrator.

## G. Install and run

See `README.md`. Short form: `pip install -r requirements.txt && pytest && cd backend && uvicorn main:app --host 127.0.0.1 --port 8000` (mock mode). Real mode: `requirements-pi.txt`, a filled config (every pin, calibration), `SPD_HARDWARE_MODE=real`, `SPD_HARDWARE_CONFIG=<path>`, then recover each slot after checking its mechanism.
