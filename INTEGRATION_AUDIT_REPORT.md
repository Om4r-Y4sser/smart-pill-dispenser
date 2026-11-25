# INTEGRATION AUDIT REPORT — Phase 1 (read-only)

Date: 2026-11-24 · Scope: Developer 1 (API layer) + Developer 2 (core) as delivered.
No source file of either developer was modified. Evidence runs were done on a **throw-away copy** (`scratchpad/integ/`), never in the project tree.

---

## 1. Executive Summary

**Integration is feasible and mostly mechanical.** Imports resolve, no circular imports exist, and both suites pass together against real modules (**179 passed** = 126 D1 + 53 D2). However the two halves were built against *different assumptions*, and nothing in either test suite crosses the boundary. Running the real API against the real core exposed **20 findings: 4 CRITICAL, 5 HIGH, 6 MEDIUM, 5 LOW.**

The critical problems are all in the seam, not in either half on its own:

| ID | Problem (verified by running the real stack) |
|---|---|
| X-01 | **No real-time events reach the browser.** `main.py` never calls D2's `set_event_publisher`; D2 never imports D1's `events.py`. After a real dispense the WebSocket received nothing. |
| X-02 | **`POST /api/doses/{id}/confirm` returns HTTP 200 "Dose confirmed as taken" for a dose that was NOT confirmed** (D2 returns `success: false`, no exception). Stored status stayed `pending`. |
| X-03 | **Manual dispense misreports outcomes:** a duplicate returns 200 "Dose dispensed…" (nothing was dispensed); disabled-schedule / wrong-weekday validation errors return 503. |
| X-04 | **Hardware mode is configured by two different env vars** (`PILL_HARDWARE_MODE` vs `SPD_HARDWARE_MODE`). `/api/device/health` can say "Mock hardware… no physical device is being controlled" while D2 is in real mode, and report `ok`/`real` while D2 is actually mock. |

**Recommended strategy:** keep both architectures; fix the seam in D1 files (API mapping, wiring, config), plus **one small, additive D2 change** (`emergency_stop()`), then replace the fake-based API tests with tests against the real core. Several behaviour decisions need your approval (§15).

---

## 2. Actual Project Architecture

```
Frontend (Next.js, not delivered)
   │ REST + WebSocket
   ▼
D1  main.py ── api/{medications,schedules,doses,device}.py ── ws_manager.py ── events.py ── config.py
   │ calls (sync, in FastAPI threadpool)            ▲ events (INTENDED: events.publish_event)
   ▼                                                │ (ACTUAL: services.dispensing_service.set_event_publisher — never wired)
D2  storage/json_storage ◄── scheduler/scheduler_service ──► services/dispensing_service ──► hardware/{__init__,mock_hardware,motor_controller,sensor_controller,alert_controller}
                                (APScheduler BackgroundScheduler)        │ uses services/timeutil (hard-coded Africa/Cairo)
                                                                         ▼
                                                              hardware.get_hardware()  (mock by default; real only via SPD_HARDWARE_MODE=real + SPD_HARDWARE_CONFIG)
```

Execution flows (as implemented):
- **Medication/Schedule CRUD:** API → `storage.*` (API-level `WRITE_LOCK`, then D2's `RLock`) → scheduler functions for schedules.
- **Scheduled dispense:** APScheduler thread → `_run_scheduled_dispense` → `dispense_medication(schedule_id, scheduled_at=<occurrence>)` → hardware → storage → (events: *no listener registered*).
- **Manual dispense:** API threadpool → pre-checks → `dispense_medication(schedule_id)` (no `scheduled_at` ⇒ today's occurrence).
- **Confirm:** API → `confirm_dose_taken(dose_id)`.
- **Emergency stop:** **no execution path** (API returns 501; D2 has no service-level function, though `hardware.stop()` exists).

## 3. Complete Directory Structure (as received)

```
backend/
  main.py config.py events.py ws_manager.py               (D1)
  api/__init__.py common.py medications.py schedules.py doses.py device.py   (D1)
  hardware/__init__.py alert_controller.py mock_hardware.py motor_controller.py sensor_controller.py   (D2)
  storage/json_storage.py data.json                        (D2)   ← storage/__init__.py NOT received
  scheduler/scheduler_service.py                           (D2)   ← scheduler/__init__.py NOT received
  services/dispensing_service.py timeutil.py               (D2)   ← services/__init__.py NOT received
  tests/test_api.py (D1, 126 tests)  tests/test_core.py (D2, 53 tests)
requirements.txt  pytest.ini  INTEGRATION_REPORT.md (D1)  INTEGRATION_REPORT (D2, received as text)
```
Missing: `__init__.py` for `storage/`, `scheduler/`, `services/` (D2's report says they exist; they were not supplied). Python 3 namespace packages made everything import anyway (verified), so this is LOW (X-17). No duplicated modules, no conflicting module names, one backend directory.

## 4. Developer 1 Responsibilities (actual)
App factory/lifespan/CORS/static serving (`main.py`); settings (`config.py`); REST routers; validation (Pydantic); API-level rollback; `events.py` publisher; `ws_manager.py` WebSocket hub; `requirements.txt`; `pytest.ini`; `test_api.py`.

## 5. Developer 2 Responsibilities (actual)
Atomic JSON storage with corruption quarantine; APScheduler integration (cron, Cairo, no catch-up, stable job ids); dispensing workflow with duplicate/overdue protection, dose state machine, event callback; hardware abstraction (mock + real STEP/DIR controller, sensors, alerts); crash recovery; `test_core.py`.

## 6. Function Contract Comparison

Sync/async: **every shared function is synchronous**. Concurrency: storage (`RLock`, atomic replace), scheduler (`RLock`), dispensing (one process-wide `RLock`) are all thread-safe.

| Function | Developer 1 Expected | Developer 2 Actual | Status | Recommended Fix |
|---|---|---|---|---|
| `storage.load_data()` | dict | deep-copied dict; creates file if missing; raises `StorageCorruptedError` | OK (API doesn't call it) | — |
| `get_all(c)` / `get_by_id(c,id)` | list / dict\|None | same; deep copies; `InvalidCollectionError(ValueError)` | OK | — |
| `create_item(c,item)` | returns item | returns stored copy; generates id if missing; duplicate id → `ValueError` | OK | — |
| `update_item(c,id,upd)` | merged dict\|None | same; ignores `id` in updates | OK | — |
| `delete_item(c,id)` | bool | bool | OK | — |
| **Storage exceptions** | (not considered) | `StorageError` / `StorageCorruptedError` | **MISMATCH (X-10)**: API returns 500 + traceback log; D2 says 503 | map `StorageError`→503 in `api/common.py`/main handler |
| `start_scheduler()` | start, then D1 calls `reload_schedules()` | starts, **runs `recover_interrupted_operations()`**, then reloads itself | Compatible; **redundant double reload (X-16)** (seen in logs) | drop D1's second call |
| `shutdown_scheduler()` | stop | waits for running dispense; idempotent | OK | — |
| `register_schedule(s)` | no return used | **returns bool**; `False` for disabled/invalid/**already-ended**/missing-med | **MISMATCH (X-07)** | check result in API |
| `update_schedule(s)` | works for registered job | returns bool; also (re)registers if absent, removes if disabled | Compatible; same bool issue | check result |
| `remove_schedule(id)` | idempotent | idempotent, no error | OK | — |
| `reload_schedules()` | no return | returns `{"registered","skipped","removed"}` | Compatible | — |
| `get_scheduler_status()` | dict | `{"running","timezone","job_count","jobs":[…]}` | OK (passed through) | — |
| `dispense_medication(sid, scheduled_at=None)` | **returns dose-log dict; raises LookupError/ValueError/ConnectionError for problems** | **never raises for expected failures**; returns `{"success","dose_id","status","message",…, "duplicate"?}`; **not a dose log** (`dose_id`, not `id`) | **MISMATCH (X-03)** | rewrite result mapping in `api/doses.py` |
| `confirm_dose_taken(id)` | returns dose dict; raises on invalid | returns `{"success", "dose_id", "status", "message"}`; `success:false` for unknown/invalid | **MISMATCH (X-02)** | map on `success` |
| `get_device_status()` | `{"status",…}` | `{"status","current_slot","last_operation","stored_status","operational","hardware_mode","hardware":{…},"hardware_error"}`; `status` may be derived (`offline`/`error`) | Compatible, but see X-05, X-11 | adapt API |
| `emergency_stop()` | optional, "if the core exposes a stop" | **not implemented** in services; `hardware.stop()` exists on every hardware object | **MISSING (X-06)** | add service function (needs approval) |
| Events: `publish_event(event,data)` / `register_event_callback(cb)` (D1 `events.py`) | core calls `events.publish_event` | core uses **own single-slot** `set_event_publisher(cb)`; callback `cb(event, dict)` | **MISMATCH (X-01)** | wire `set_event_publisher(events.publish_event)` in lifespan |
| Callback signature | `(event: str, data: dict) -> None` | identical | OK | — |
| `hardware.shutdown_hardware()` | not known to D1 | stops hardware, releases GPIO | **NOT CALLED (X-08)** | call in lifespan shutdown |
| Env/config | `PILL_*` (config.py) | `SPD_*` (hardware, storage, late/early limits) | **CONFLICT (X-04, X-12, X-13)** | one namespace |
| Timezone | configurable `PILL_TIMEZONE` | hard-coded `Africa/Cairo` in `services/timeutil.py` | **CONFLICT (X-12)** | make D1 constant |
| Data schema/statuses | spec | identical statuses; `last_operation` stored as string (spec allows) | OK | — |

## 7. Import and Dependency Audit

- **Verified:** from `backend/`, `import main, hardware, storage.json_storage, scheduler.scheduler_service, services.dispensing_service` succeeds with the real modules; no circular imports (D2: scheduler→services→storage/hardware/timeutil; D1: api→{scheduler,services,storage,config}; core never imports D1).
- No module depends on CWD (D2 resolves data path relative to its file; D1 expects `backend/` on `sys.path`, provided by `pytest.ini` and the documented run command).
- GPIO is imported lazily only in real mode (`hardware.load_rpi_gpio`); `import main` pulls no GPIO.
- Dependencies: D2 needs `apscheduler>=3.10,<4`, `tzdata`, `pytest` — all already in `requirements.txt` (`APScheduler>=3.10.4,<4.0`). No conflicts. `RPi.GPIO` rightly absent (X-20: add a Pi-only requirements file).
- Python: D2 uses `from __future__ import annotations` (3.9-safe); D1 uses `typing` generics. Both ≥3.9. Verified on 3.13 only.
- Warning: Starlette now suggests `httpx2` for `TestClient` (cosmetic).

## 8. Detected Conflicts and Incompatibilities

Each lists: D1 expects → D2 actually does → why it matters → fix → files.

### CRITICAL
**X-01 Event bridge never connected.** D1 expects core to call `events.publish_event`; D2 exposes `dispensing_service.set_event_publisher` and never imports `events`. `main.py` only calls `register_event_callback`. *Evidence:* probe `events` → `ds._publisher set by main: None`; WS received **NONE** after a real 200 dispense (`dispensing_service._publish`, `main.create_app.lifespan`). *Impact:* dashboard never updates live; `dose_taken`/`sensor_alert` lost. *Fix:* in lifespan `set_event_publisher(events.publish_event)`; `set_event_publisher(None)` on shutdown. *Files:* `main.py`.

**X-02 Confirm reports success on failure.** `api/doses.py::confirm_dose` returns `{"message":"Dose confirmed as taken","dose":result}` regardless of `result["success"]`. *Evidence:* probe `confirm` → HTTP 200 with `"success": false`, stored status `pending`. *Impact:* UI could show a dose as taken that is not — directly violates "dispensed ≠ taken" and "never report success on failure". *Fix:* if `success` false → 404 (unknown) / 409 (invalid state) with D2's message. *Files:* `api/doses.py`.

**X-03 Manual dispense outcome misreported.** `api/doses.py::dispense_now` only checks `status=="failed"`. *Evidence:* probe `dispense` → duplicate (`success:false, duplicate:true`) returns **200 "Dose dispensed. It is NOT marked…"**; disabled schedule → 503 "Schedule is disabled"; wrong weekday → 503. Also `missed` → 200 "processed". *Impact:* tells the user medication was dispensed when it wasn't; validation errors masquerade as hardware outages. D2 distinguishes: validation/duplicate/missed have no new dose or `duplicate`/`missed`, hardware failure has a `dose_id` and `status:"failed"`. *Fix:* map `success` + `duplicate` + `status` + presence of dose (table in §15 D-1); return `{message, result}`. *Files:* `api/doses.py`.

**X-04 Hardware mode: two sources of truth.** `config.py` reads `PILL_HARDWARE_MODE`; D2 reads `SPD_HARDWARE_MODE`. `api/device.py::device_health` reports `settings.hardware_mode`. *Evidence:* env A (`SPD_HARDWARE_MODE=real`) → health says `hardware_mode: "mock"`, note "no physical device is being controlled" while `/status` says `hardware_mode: "real"`; env C (`PILL_HARDWARE_MODE=real` only) → health `status: ok`, `hardware_mode: "real"` while core actually runs mock. Also real mode can't be enabled via the documented `PILL_HARDWARE_MODE`. *Impact:* misleading claims about physical hardware — the exact thing the spec forbids. *Fix:* health must take `hardware_mode` from `get_device_status()["hardware_mode"]`; one env namespace (D-2). *Files:* `api/device.py`, `config.py`, `INTEGRATION_REPORT.md`.

### HIGH
**X-05 Device `error` latch blocks API recovery.** D2 keeps device `error` until the next *successful* dispense (D2 report §10). D1 `_ensure_device_ready()` refuses dispense when status is `error`/`offline`. *Evidence:* probe `recovery` → after one sensor failure and hardware fixed: `retry → 503 "Device is error; cannot dispense"`; health stays `degraded`. *Impact:* once any failure occurs, manual dispense is impossible until restart/scheduled success. *Fix:* block only `moving`/`dispensing` (and `offline`); let D2's own hardware refusals protect safety (D-4). *Files:* `api/doses.py`.

**X-06 Emergency stop not implemented.** Endpoint returns 501 (honest). D2 has no `emergency_stop`, but `hardware.get_hardware().stop()` exists (`MotorController.stop` is non-blocking, sets a stop event; `MockHardware.stop`). *Evidence:* probe `estop`. *Impact:* no software stop path; a running dispense can't be interrupted from the UI. *Fix (needs approval, touches D2):* add `services.dispensing_service.emergency_stop()` that calls `hw.stop()` **without taking `_DISPENSE_LOCK`**, marks device `error`/position unknown, alerts, publishes `device_status_changed`; API calls it. Hardware effect can only be verified on real hardware. *Files:* `services/dispensing_service.py` (D2), `api/device.py`, tests.

**X-07 Scheduler return values ignored.** `register_schedule`/`update_schedule` return `False` for already-ended schedules etc.; `api/schedules.py` ignores it. *Evidence:* probe `pastend` → PUT `end_date` 5 days ago, `enabled:true` → **200**, scheduler `job_count: 0`. *Impact:* "enabled" schedule that will never fire, reported as success. *Fix:* validate `end_date >= today` when enabled (422) and treat a `False` result as a failed sync → rollback (D-5). *Files:* `api/schedules.py`.

**X-08 Hardware never shut down.** D2 §12: call `hardware.shutdown_hardware()` after `shutdown_scheduler()`. `main.py` doesn't. *Impact:* in real mode GPIO/motor-driver enable lines aren't released on exit. *Fix:* call it in lifespan `finally`. *Files:* `main.py`.

**X-09 Tests encode the wrong contract.** `test_api.py::FakeService` raises `LookupError`/`ValueError` and returns dose logs — D2 does neither. *Evidence:* 126 tests pass while X-02/X-03/X-05/X-07 exist. D1's `INTEGRATION_REPORT.md` §7 assumptions are contradicted by D2's code. *Fix:* real-module API tests + `test_integration.py` (§12). *Files:* `tests/test_api.py`, new `tests/test_integration.py`, `INTEGRATION_REPORT.md`.

### MEDIUM
**X-10** Storage errors → generic 500. `StorageCorruptedError` bubbles from `get_all` (probe `corrupt`: HTTP 500, full traceback logged). D2 recommends 503. Fix in `api/common.py`/`main.py` exception handler; also include in health.
**X-11 Information leakage.** `/api/device/status` returns D2's `hardware` block verbatim; with a bad config it contains the server file path (verified: `/home/pi/secret/hw.json` appears in the response). D2 messages also embed `str(exc)` (`"Unexpected error: {exc}"`, `"Carousel movement error: {exc}"`) which D1 passes to clients and which are stored in dose logs. Violates "no internal file paths to frontend". Fix: whitelist/sanitize fields in `device.py`; sanitize messages in `doses.py`.
**X-12 Timezone split.** `config.PILL_TIMEZONE` is configurable (used for `created_at`), D2 is hard-coded Cairo (`services/timeutil.py`). Fix: make D1 timezone a constant (spec says Africa/Cairo) or have D2 read config.
**X-13 Dead/duplicate config.** `PILL_DATA_PATH` is read by nobody (D2 uses `SPD_DATA_FILE`); D1's report told D2 to use it. `PILL_HARDWARE_MODE` likewise. Fix with D-2.
**X-14 Event payload mismatch.** D1's report suggested `data` shapes; D2's real payloads: `dispensing_started` (sent twice, 2nd with `phase:"dispensing"`), `device_status_changed` → `data["device"]`, all carry their own `timestamp` plus `dose_id, schedule_id, medication_id, scheduled_at`. Frontend contract must follow D2's. Fix: document in final report; no code change.
**X-15 Manual-dispense semantics.** Without `scheduled_at`, D2 uses *today's date + the schedule's time*: a manual "dispense now" is possible **once per day per schedule**, only if schedule is enabled, today is a scheduled weekday and within date range. D1 pre-checks allow disabled schedules (then 503). Fix: align pre-checks (409 for disabled), document once-per-day.

### LOW
**X-16** `start_scheduler()` already reloads; D1 reloads again (harmless, logged twice).
**X-17** `storage/`, `scheduler/`, `services/` `__init__.py` not supplied (works as namespace packages; add them).
**X-18** No authentication; `PILL_HOST=0.0.0.0` would expose dispense/stop to the LAN. Default `127.0.0.1` is safe; document.
**X-19** `confirm_dose_taken` takes `_DISPENSE_LOCK`, so a confirm request waits while hardware is moving; sync endpoints hold threadpool threads during motion. Acceptable at single-user scale; note for frontend timeouts.
**X-20** No Pi-only requirements file for `RPi.GPIO`; `httpx2` deprecation warning.

**Count: 20 (4 critical, 5 high, 6 medium, 5 low).**

## 9. Missing Implementations
1. Emergency stop (service function + endpoint wiring) — X-06.
2. Event wiring — X-01.
3. `shutdown_hardware` call — X-08.
4. A real recalibration/homing operation: `MotorController.set_known_slot()` exists but nothing exposes it (see §11).
5. Integration tests (API ↔ real core, scheduler ↔ service, events ↔ WebSocket).
6. `__init__.py` files for D2 packages.
7. Pi requirements file and a hardware config template (`SPD_HARDWARE_CONFIG`), deliberately without invented pin values.

## 10. Security and Reliability Issues
- **Duplicate/concurrent dispensing:** well protected. D2 serialises everything under one lock and de-duplicates per `(schedule_id, minute-occurrence)` *before* any hardware call (verified by D2 tests incl. 10 concurrent threads); D1 adds a non-blocking lock. ✔
- **Storage:** atomic temp-file + fsync + replace; corrupt files quarantined, never auto-reset. ✔ (API error mapping needs X-10.)
- **Scheduler duplicate jobs:** stable id `schedule:<id>` + remove-before-add. ✔ (probe logs show replace works.)
- **Lock ordering (deadlock check):** API `WRITE_LOCK` → scheduler `_lock` → storage lock; scheduler `reload` holds `_lock` → storage; dispensing `_DISPENSE_LOCK` → storage. No cycle found by inspection. Not stress-tested.
- **Rollback:** API-level rollbacks (create/update schedule) rely on D2 functions not raising; with the bool-return behaviour (X-07) the rollback path is currently never triggered for "not registered".
- **Input validation:** strong at API; D2 re-validates independently (defence in depth). ✔
- **Error exposure:** X-11. Unhandled errors return a safe body (verified by test) but logs contain full traces (fine).
- **Recovery:** `start_scheduler()` marks interrupted `pending/dispensing` doses `failed` and never re-dispenses. ✔ Overdue occurrences recorded `missed`, never dispensed late. ✔

## 11. Hardware Integration Risks
Nothing below has been tested on a Raspberry Pi; **no physical hardware claim is made.** Mock/fake-GPIO behaviour only.
1. **Wrong-slot risk after restart:** `MotorController._ensure_ready` sets `_slot = start_slot` on every start; there is no homing, and one digital position sensor cannot identify slots (D2 acknowledges this). After a restart the software may believe the carousel is at `start_slot` when it is not, and the sensor would still read "aligned" → possible dispensing from the wrong medication slot. Needs a mechanical/homing decision; software alone can't fix it.
2. **Unknown position after any failure:** `move_to_slot` sets `_slot=None`; later moves refuse ("recalibrate with set_known_slot()"). No API/UI path calls `set_known_slot`, so real hardware stays unusable until restart (interacts with X-05).
3. **Dispense uses the same stepper as the carousel** (D2 assumption). `dispense()` rotates the carousel by `quantity × dispense_steps_per_unit` but does not update `_slot`; slot tracking can drift. Needs confirmation of the real mechanism.
4. **Emergency stop** is a stop-event + driver disable in the motor loop (`MotorController.stop`), untested on real driver hardware; also leaves position unknown. Must not be advertised as a safety-rated e-stop; the physical power switch remains the real one.
5. Only a generic STEP/DIR driver is supported; alerts block the dispensing thread ≈1 s in real mode.
6. Real mode correctly refuses everything unless `SPD_HARDWARE_MODE=real` **and** a valid config with `"enabled": true` (verified for the unconfigured case by D2's tests and my env-A probe: device `offline`). No silent fallback to mock. ✔

## 12. Existing Test Coverage Assessment

| Suite | Modules used | Crosses D1↔D2? | Result (real modules present) |
|---|---|---|---|
| `test_api.py` (126) | D1 real; D2 **replaced by in-memory fakes** bound onto router modules | **No** | pass |
| `test_core.py` (53) | D2 real, MockHardware/FakeGPIO | No (no API) | pass |
| Both from project root | — | — | **179 passed**, no cross-contamination (my import stubs are removed after import) |

Fixtures hide: wrong exception convention (X-09), the event wiring (X-01 — the WS tests publish via `events.publish_event` directly), result structure, bool returns. Needed: (a) API tests on real storage/scheduler/service with a temp `SPD_DATA_FILE` and `MockHardware`; (b) event path test (dispense → WebSocket message); (c) fault injection via real `MockHardware.simulate(...)`; (d) concurrency (manual dispense vs scheduled job); (e) corrupt-storage → 503; (f) lifecycle with real scheduler (start/shutdown, no duplicate jobs after restart); (g) env-mode consistency. Tests run from the project root (`pytest.ini`) and from `backend/`.

## 13. Recommended Integration Strategy
1. Treat D2's behaviour as authoritative for the core contract (it is the safer, richer implementation); adapt D1's API layer to it rather than rewriting D2.
2. Single configuration source in `config.py`, using D2's `SPD_*` names for hardware/data so D2 stays untouched.
3. Wire events through D1's `events.publish_event` (keeps multi-listener support) via D2's `set_event_publisher`.
4. Exactly one additive D2 change: `emergency_stop()`. Everything else in D2 unchanged.
5. Replace fake-based API tests with real-module tests; keep a small number of monkeypatched real functions only for scheduler/storage failure injection.

## 14. Exact List of Files That Need Modification

| File | Owner | Change | Findings |
|---|---|---|---|
| `backend/main.py` | D1 | wire `set_event_publisher`; call `shutdown_hardware`; remove redundant reload; StorageError handler | X-01 X-08 X-10 X-16 |
| `backend/config.py` | D1 | one env namespace (`SPD_*` for hardware/data); fixed timezone; remove dead settings | X-04 X-12 X-13 |
| `backend/api/doses.py` | D1 | result→HTTP mapping; device pre-check relaxed; sanitize messages; pre-check schedule enabled | X-02 X-03 X-05 X-11 X-15 |
| `backend/api/schedules.py` | D1 | check bool results; reject ended schedules when enabled | X-07 |
| `backend/api/device.py` | D1 | health mode from device status; sanitize status payload; real emergency stop | X-04 X-06 X-11 |
| `backend/api/common.py` | D1 | `StorageError`→503; message sanitizing helper | X-10 X-11 |
| `backend/tests/test_api.py` | D1 | rewrite to real core | X-09 |
| `backend/tests/test_integration.py` | new | integration/failure/concurrency tests | X-09 |
| `INTEGRATION_REPORT.md` | D1 | correct wrong assumptions | X-09 X-13 X-14 |
| `backend/services/dispensing_service.py` | **D2** | add `emergency_stop()` (additive) — **needs approval** | X-06 |
| `backend/{storage,scheduler,services}/__init__.py` | D2 | create (empty) | X-17 |
| `requirements-pi.txt` (+ README note) | new | Pi-only GPIO dependency | X-20 |
| `backend/api/medications.py`, `ws_manager.py`, `events.py`, scheduler/storage/hardware/timeutil | — | **no change expected** | — |

## 15. Integration Execution Plan and Decisions Needing Your Approval

**Execution plan (Phase 2):** (1) full backup copy of the received tree + reports → `backup_original/`; (2) assemble real tree, add `__init__.py`; (3) config unification; (4) event wiring + lifecycle (events, shutdown_hardware); (5) fix doses/schedules/device mapping; (6) emergency stop; (7) real-module API tests, then integration/failure/concurrency tests (mock hardware only, never real motors); (8) full regression; (9) `FINAL_INTEGRATION_REPORT.md` with real test counts and an explicit "hardware not verified" section.

**Decisions I need from you:**

- **D-1 HTTP mapping of service results** (proposal).
  Confirm: unknown dose → 404; non-`dispensed` dose → 409. Dispense: unknown schedule → 404; `duplicate` → 409; `missed` → 409; rejected before any dose log (disabled / weekday / range / inactive / invalid slot) → 409; failed after dose log creation (hardware/sensor) → 503; success → 200 `{message, result}`. OK?
- **D-2 One env namespace.** Proposal: `config.py` reads `SPD_HARDWARE_MODE`, `SPD_DATA_FILE`, `SPD_HARDWARE_CONFIG` names (D2 unchanged) and keeps `PILL_*` only for API settings (host, port, CORS, log level, frontend dir); `PILL_HARDWARE_MODE`, `PILL_DATA_PATH`, `PILL_TIMEZONE` removed. Alternative: rename D2's variables (touches 3 D2 files). Which?
- **D-3 Emergency stop:** may I add the additive `emergency_stop()` to D2's `dispensing_service.py`? (API must not touch hardware directly.) Semantics: stop immediately, mark device `error`/position unknown, alert, publish event; verified only against mock.
- **D-4 Error latch:** proposal — API no longer pre-blocks on device `error`; only on `moving`/`dispensing`/`offline`, relying on D2's own safe refusals. Alternative: add an explicit "acknowledge/clear error" operation in D2 (more code, safer UX).
- **D-5 Ended schedules:** proposal — enabled schedule with `end_date` in the past → 422; any `False` from register/update treated as failed sync with rollback.
- **D-6 Timezone:** proposal — fixed `Africa/Cairo` in D1 (matches the spec and D2), no env override.
- **D-7 Event wiring:** proposal — `set_event_publisher(events.publish_event)`, D2's payload shapes become the frontend contract.
- **D-8 Manual dispense:** keep `scheduled_at=None` (once per day per schedule) and require an enabled schedule. Confirm this is the intended behaviour for "dispense now".
- **D-9 Hardware homing/recalibration** (X-11 §11.1–2): out of scope for the software integration unless you want an API/CLI recalibration action added later. Confirm it can stay a documented limitation.

## Evidence index
- Scratch tree: `scratchpad/integ/` (project tree + D2 files laid out per the spec). Probe script `probe.py` (scenarios `events, confirm, dispense, recovery, pastend, env, corrupt, estop`).
- Real-module import: OK. Both suites together: **179 passed, 0 failed**.
- Probe results quoted above are actual outputs; none involved real hardware (mock only).
- Project tree verified untouched before this report was written.

---

## ADDENDUM (Phase 2) — Corrected hardware findings

**This addendum supersedes §11 "Hardware Integration Risks" and every statement above that assumes a shared carousel.** The authoritative hardware is three fixed slots (Panadol, Augmentin, Pectol), each with its own 3D-printed rotary mechanism, its own 28BYJ-48 5 V stepper and its own ULN2003 driver; no shared carousel or motor.

### Answers to the 15 hardware-code audit questions (Developer 2's code as received)
1. **Motor model assumed:** one shared carousel motor (`move_to_slot`, `start_slot`, `set_known_slot`). 2. **Driver assumed:** STEP/DIR style; no ULN2003 coil sequencing. 3. **28BYJ-48 support:** none. 4. **Full/half-step:** not implemented. 5. **Steps configuration:** only `steps_per_slot` for carousel travel. 6. **Time- or step-based:** step-based. 7. **Sensors assumed:** position and dispense sensors that do not exist in the design. 8. **Slot → motor selection in the service:** never; the service called carousel functions. 9. **Independent pins per motor:** no. 10. **Emergency stop in the service:** none (`stop()` existed in hardware only). 11. **Mock model:** one carousel. 12. **Tests:** no slot-independence tests; 7 carousel-specific tests. 13. **Position tracking:** assumed "known slot", not commanded/assumed/verified. 14. **Failure handling:** a failed move could still be logged as dispensed by callers that ignored `success`. 15. **Wrong-motor safeguards:** none (single motor).

### Resolution
Adapted, not rewritten blindly: reusable `StepperMotor` instantiated three times (`stepper_motor.py`), `MotorController` as a bank with per-slot readiness (`slots.py`), per-slot recovery, `emergency_stop()` in the service, mock with the same interface, pins left `null` in the template. Details, file list and test results: `FINAL_INTEGRATION_REPORT.md`. The carousel-assuming tests were replaced (documented there), not silently deleted.
