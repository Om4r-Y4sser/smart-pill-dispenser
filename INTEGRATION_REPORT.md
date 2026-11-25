# INTEGRATION REPORT — Developer 1 (API layer)

Audience: Developer 2. Everything needed to integrate is here; no access to the original conversation is required.

**Verification status:** `pytest` → **126 passed, 0 failed** (Python 3.13, FastAPI 0.165, Pydantic 2.14, APScheduler 3.11). The tests use in-memory fakes of your three modules, so they prove the API layer honours the contracts, **not** that your real modules behave as assumed in §7. Run them against your real modules as soon as they exist (§11).

---

## 1. Files created and modified

Created (all inside Developer 1's area unless noted):

| Path | Purpose |
|---|---|
| `backend/main.py` | App factory `create_app()`, lifespan, CORS, routers, WebSocket, optional static frontend |
| `backend/config.py` | Settings from `PILL_*` env vars (no FastAPI import; safe for core to import) |
| `backend/events.py` | **Framework-free event publisher — the only module core needs to emit events** |
| `backend/ws_manager.py` | WebSocket `ConnectionManager` + `/ws/device` endpoint |
| `backend/api/__init__.py` | Package marker |
| `backend/api/common.py` | Shared helpers: `WRITE_LOCK`, UUID/timestamp, error mapping, scheduler resync |
| `backend/api/medications.py`, `schedules.py`, `doses.py`, `device.py` | Routers |
| `backend/tests/test_api.py` | API tests (126) |
| `requirements.txt` | Root dependencies |
| `pytest.ini` (project root) | `testpaths = backend/tests`, `pythonpath = backend` — **also makes your `test_core.py` importable** |
| `INTEGRATION_REPORT.md` | This file |

Supporting files beyond the assigned list: `events.py`, `ws_manager.py`, `api/common.py`, `pytest.ini`. No Developer 2 file was created or modified. **I did not create `storage/data.json`, `__init__.py` for `storage/`, `scheduler/`, `services/`, `hardware/`** — those belong to you.

## 2. API endpoints

| Method | Path | Success | Errors |
|---|---|---|---|
| GET | `/api/medications` | 200 list | — |
| GET | `/api/medications/{id}` | 200 | 404 |
| POST | `/api/medications` | 201 | 409 slot taken, 422 |
| PUT | `/api/medications/{id}` | 200 (+`disabled_schedule_ids`) | 404, 409, 422, 500 |
| DELETE | `/api/medications/{id}` | 200 | 404, 409 has schedules/dose logs |
| GET | `/api/schedules` | 200 list | — |
| GET | `/api/schedules/{id}` | 200 | 404 |
| POST | `/api/schedules` | 201 | 404 medication, 409 inactive medication, 422, 500 scheduler failure |
| PUT | `/api/schedules/{id}` | 200 | 404, 409, 422, 500 (rolled back) |
| PATCH | `/api/schedules/{id}/toggle[?enabled=true\|false]` | 200 | 404, 409, 500 |
| DELETE | `/api/schedules/{id}` | 200 | 404, 500 |
| GET | `/api/doses?status=&medication_id=&schedule_id=&date=YYYY-MM-DD` | 200 list | 422 |
| GET | `/api/doses/{id}` | 200 | 404 |
| POST | `/api/doses/{id}/confirm` | 200 `{message, dose}` | 404, 409 invalid transition, 503, 500 |
| POST | `/api/doses/dispense/{schedule_id}` | 200 `{message, dose}` | 404, 409 busy/duplicate/inactive, 503 device/failed dose, 500 |
| GET | `/api/device/status` | 200 | 503 |
| GET | `/api/device/scheduler` | 200 | 503 |
| GET | `/api/device/health` | 200 (always, while backend is up) | — |
| POST | `/api/device/emergency-stop` | **501 Not Implemented** (see §12) | — |
| WS | `/ws/device` | event stream (§6) | — |

Error bodies are `{"detail": "<safe message>"}` (422 uses FastAPI's standard list). Unhandled errors return `{"detail": "Internal server error"}` with no traceback or paths.

**Behavioural rules you should know about:**
- `PUT` on medications/schedules is a **partial update** (only supplied fields change; empty body or `null` for non-nullable fields → 422; unknown fields → 422). `end_date: null` is allowed on schedules.
- Slot uniqueness: one **active** medication per slot (409). Inactive medications don't occupy a slot. No maximum slot is enforced.
- Deactivating a medication calls `remove_schedule(id)` and sets `enabled=false` for each of its enabled schedules, *before* saving the medication.
- Enabling a schedule for an inactive medication → 409.
- Deleting a medication that any schedule or dose log references → 409 (deactivate instead). So no orphans are possible. Deleting a schedule never touches dose logs.
- `days` is stored sorted; `start_date`/`end_date` stored as `YYYY-MM-DD` strings; `created_at` is ISO-8601 in `Africa/Cairo` (offset included).
- `GET /api/doses?date=` matches the first 10 characters of `scheduled_at`.
- Manual dispense is allowed even if the *schedule* is disabled (it uses the schedule only to pick the medication); blocked if the medication is inactive.

## 3. Storage functions used (exact contract, no deviations)

`get_all`, `get_by_id`, `create_item`, `update_item`, `delete_item`. (`load_data` is not called by the API.)
Collections used: `medications`, `schedules`, `dose_logs`. API never writes `dose_logs` and never touches `device`.
`update_item` returning `None` is treated as 404; `delete_item` returning `False` as 404.

## 4. Scheduler functions used

| Function | Called when |
|---|---|
| `start_scheduler()` | startup (step 3) |
| `reload_schedules()` | startup (step 4); also after a *partial* failure, to re-sync from JSON |
| `shutdown_scheduler()` | shutdown (also if startup fails after start) |
| `register_schedule(schedule)` | create enabled schedule; update/toggle disabled→enabled |
| `update_schedule(schedule)` | update a schedule that was and remains enabled |
| `remove_schedule(schedule_id)` | enabled→disabled; delete of an **enabled** schedule; medication deactivation |
| `get_scheduler_status()` | `GET /api/device/scheduler` |

The API never creates APScheduler jobs itself.

## 5. Dispensing service functions used

`dispense_medication(schedule_id)` (called without `scheduled_at`), `confirm_dose_taken(dose_id)`, `get_device_status()`.
The API never changes dose status and contains no dispensing logic.

## 6. WebSocket / event publishing interface

### What core code must do

```python
from events import publish_event          # no FastAPI, no circular imports

publish_event("dispensing_started", {"schedule_id": sid, "medication_id": mid, "slot": slot})
```

* **Exact callback signature** (registered by `main.py` at startup via `events.register_event_callback`):
  `callback(event: str, data: dict) -> None`
* `publish_event(event: str, data: dict | None = None) -> None` is **thread-safe**, **never raises** (callback errors are logged and skipped), and is a silent no-op when nobody is listening (e.g. in `test_core.py`, where nothing is registered).
* Core never needs to import `main`, `ws_manager`, FastAPI or any router.
* Other helpers in `events.py`: `register_event_callback`, `unregister_event_callback`, `clear_event_callbacks`, `callback_count`.

### Who publishes what — **action needed**
The API layer publishes **no** events itself. **Your service/scheduler/hardware code must call `publish_event`**, otherwise the frontend receives nothing. Expected events:

| event | suggested `data` |
|---|---|
| `dispensing_started` | `{"schedule_id", "medication_id", "slot"}` |
| `dispensing_completed` | `{"schedule_id", "medication_id", "dose_id"}` |
| `dispensing_failed` | `{"schedule_id", "medication_id", "dose_id", "reason"}` |
| `dose_taken` | `{"dose_id", "medication_id"}` (publish from `confirm_dose_taken`) |
| `device_status_changed` | the device dict `{"status", "current_slot", "last_operation"}` |
| `sensor_alert` | `{"detail": "..."}` |

Event names/`data` shapes are not enforced by the API; the frontend developer should be told the final shapes.

### Wire format sent to browsers
```json
{"event": "dispensing_started", "data": {...}, "timestamp": "2026-11-23T06:00:00+00:00"}
```
(timestamp is UTC, added by `ws_manager`). On connect each client first receives `{"event": "connected", ...}`. A client may send the text `ping` and gets `{"event": "pong"}`.

Broadcasting from worker threads works because `main.py` stores the server event loop and the registered callback is `ConnectionManager.broadcast_threadsafe`, which schedules the send on that loop. Dead clients are dropped; sends time out after 5 s.

## 7. Expected return structures / error conventions of your service functions (ASSUMPTIONS — please verify)

The contract only said `-> dict`. I assumed:

* `dispense_medication(schedule_id)` returns the **dose log dict** (schema in the spec). If its `status == "failed"` the API answers **503** with `detail = dose["message"]`; if `"dispensed"` the message says it is not yet taken.
* `confirm_dose_taken(dose_id)` returns the **updated dose log dict**.
* `get_device_status()` returns the device dict with at least `"status"` ∈ `idle|moving|dispensing|error|offline`.
* `get_scheduler_status()` returns a JSON-serialisable dict (e.g. `{"running": bool, "jobs": [...]}`); passed through untouched.
* **Exceptions** are how the services signal problems. The API maps them:

| Raise | HTTP |
|---|---|
| `LookupError` / `KeyError` (not found) | 404 (message shown) |
| `ValueError` (invalid state, e.g. confirming a non-`dispensed` dose, already dispensing) | 409 (message shown — keep it free of paths/secrets) |
| `ConnectionError` / `TimeoutError` (hardware unreachable) | 503 (generic message) |
| anything else | 500, generic message, logged |

  Please use these exception types (or subclasses). If you prefer custom exceptions, subclass those.
* Before a manual dispense the API calls `get_device_status()`: `moving`/`dispensing` → 409, `offline`/`error` → 503. A global lock additionally rejects a second concurrent manual dispense (409). **Scheduled** dispensing does not pass through this lock, so `dispense_medication` itself must be safe against concurrent calls (e.g. its own lock, since there is one physical carousel).
* **Idempotence:** the API calls `remove_schedule` only for schedules that were enabled, and `register_schedule` only when enabling, so it never relies on removing a non-existent job. It does expect `update_schedule(schedule)` to work for an already-registered job, and `register_schedule(schedule)` not to fail if the job already exists (replace_existing).
* `create_item` / `update_item` return the full stored item; `update_item` must merge `updates` into the existing item (partial update).
* Core modules should be importable with **no side effects** (no GPIO import, no scheduler start) so `import main` works on Windows.

## 8. Dependencies in `requirements.txt`

`fastapi`, `uvicorn`, `websockets` (WebSocket transport under uvicorn), `pydantic>=2.5` (v2 API is used), `APScheduler>=3.10.4,<4.0`, `tzdata` (Windows needs it for `ZoneInfo("Africa/Cairo")`), `pytest`, `httpx` (TestClient). No GPIO package is listed; add e.g. `RPi.GPIO`/`gpiozero` only on the Pi (consider a `requirements-pi.txt`). If you need more packages, add them and say why.

## 9. Environment variables / configuration

| Variable | Default | Notes |
|---|---|---|
| `PILL_HOST` | `127.0.0.1` | Set `0.0.0.0` to reach the Pi from another device on the LAN |
| `PILL_PORT` | `8000` | 1–65535 |
| `PILL_CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | comma-separated |
| `PILL_TIMEZONE` | `Africa/Cairo` | IANA name; validated at startup |
| `PILL_HARDWARE_MODE` | `mock` | `mock` or `real`; anything else aborts startup. Never inferred from the OS |
| `PILL_DATA_PATH` | `backend/storage/data.json` | **Available for your storage module; the API does not read it itself** |
| `PILL_LOG_LEVEL` | `INFO` | |
| `PILL_FRONTEND_DIST` | `<project>/frontend/out` | served at `/` only if it contains `index.html` |

Core code can read these via `from config import get_settings` (`settings.hardware_mode`, `settings.use_real_hardware`, `settings.timezone`, `settings.data_path`). **Your storage and hardware modules should use these** so there is one source of truth. No GPIO pins or calibration values are defined anywhere in my code.

Static frontend: if the Next.js `out/` folder exists, FastAPI serves it at `/`. API and WebSocket routes are registered first, so the static mount cannot shadow them (tested); unknown `/api/...` paths return 404, not the HTML shell.

## 10. Install and run

```bash
# from the project root (Python 3.9+; Windows PowerShell shown)
python -m venv .venv
.venv\Scripts\activate            # Linux/Pi: source .venv/bin/activate
pip install -r requirements.txt

cd backend                        # IMPORTANT: contracts use top-level imports (storage.…, scheduler.…)
uvicorn main:app --host 127.0.0.1 --port 8000
# or: python main.py              # uses PILL_HOST / PILL_PORT
```
Interactive docs: `http://127.0.0.1:8000/docs`. Startup order: config → register event callback → `start_scheduler()` → `reload_schedules()` → serve. Shutdown: `shutdown_scheduler()` → close WebSockets. A failure in `start_scheduler()` or `reload_schedules()` **aborts startup** (no silent continue); the scheduler is shut down if it had started.

Real hardware (Pi only, after your hardware layer is ready): `export PILL_HARDWARE_MODE=real`.

## 11. Run the tests

```bash
# from the project root (pytest.ini sets paths)
pytest
pytest backend/tests/test_api.py -v
# or, from backend/:  python -m pytest tests/test_api.py
```
Result at hand-off: **126 passed, 0 failed.** Coverage: medication/schedule/dose/device APIs, validation, rollback paths, scheduler mock integration, duplicate-dispense protection, WebSocket (connect, receive, multi-client, dead client, ping), event publisher isolation, lifespan (start, stop, failure cleanup), safe 500s, CORS, static serving, config.

How the tests treat your modules: `test_api.py` binds in-memory fakes onto the API modules, so it works whether or not your modules exist. If a contract module is missing it installs a throw-away import stub and removes it from `sys.modules` after importing `main`, so it cannot affect your `test_core.py`. If the real modules exist, they are imported (so import errors / GPIO imports in them **will** surface) but are not exercised.
There is one harmless warning: Starlette now suggests `httpx2` for `TestClient`; `httpx` still works.

## 12. Assumptions and unresolved integration issues

1. **Emergency stop is NOT implemented.** The agreed contracts expose no stop function, so `POST /api/device/emergency-stop` returns **501** with an honest message. Proposal: add `emergency_stop() -> dict` to `services.dispensing_service` (stop motor, set device status, publish `device_status_changed`). Once it exists, the endpoint is a few lines.
2. **Event emission is yours** (§6). Without `publish_event` calls in the core, WebSocket clients only get `connected`.
3. **Return/exception conventions** in §7 are assumptions; the contract was silent. Mismatches will show up as 500/409/404 differences, not crashes.
4. **Concurrency:** API write sequences are serialised by a process-local lock, and manual dispense by a non-blocking lock. Your storage should still be internally thread-safe (scheduler threads and the API threadpool both call it), ideally with atomic writes (write temp file, then replace) to survive power loss on the Pi.
5. **Scheduler failure handling:** on create, the schedule is deleted again; on update, stored values are restored and `reload_schedules()` is called to re-converge. This relies on `reload_schedules()` being safe to call at any time and idempotent (rebuilding all jobs from JSON without duplicates).
6. **Single worker only:** run exactly one uvicorn process (no `--workers N`), otherwise the scheduler would run in each worker and dispense multiple times.
7. **Missed doses:** nothing in the API sets `missed`; that transition belongs to your service/scheduler.
8. **Python version:** code uses `typing.Optional/List` (no `X | None` at runtime), so Python 3.9+ works (Pi OS Bullseye included).
9. Medication name ≤100 chars and description ≤500 chars are validation limits I chose (not in the spec); no slot maximum exists.

## 13. Deviations from the shared contracts

**None** in function names, signatures, JSON schema, directory layout or status values. Additions only: the four supporting files in §1, the `pytest.ini`, the `501` emergency-stop endpoint, and the `PATCH …/toggle` endpoint (the optional one in the spec).

---

> **SUPERSEDED NOTES (Phase 2).** This is Developer 1's original report. Where it says the API returns 501 for emergency stop, allows any positive slot number, reads `PILL_HARDWARE_MODE`/`PILL_TIMEZONE`, or assumes the core signals errors by raising exceptions, that is **no longer true**. Current behaviour (3 fixed slots, `SPD_*` vs `PILL_*`, `success`-field mapping, working software stop, per-slot recovery, event schema) is in `FINAL_INTEGRATION_REPORT.md`. The original is preserved unchanged in the backup.
