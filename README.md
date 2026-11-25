# Smart Pill Dispenser (educational prototype)

FastAPI backend + core (storage, scheduler, dispensing service, hardware layer) for a 3-slot pill dispenser
(Raspberry Pi 3B target, one 28BYJ-48 + ULN2003 per slot). Frontend (Next.js) is served from `frontend/out` if built.
**Not a medical device. Hardware behaviour is not physically verified — read `HARDWARE.md`.**

## Install (development / mock mode — Windows, Linux, macOS)
```
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pytest                                                 # 372 tests, no hardware needed
cd backend && uvicorn main:app --host 127.0.0.1 --port 8000     # exactly ONE worker
```
Default is mock hardware: nothing physical is controlled. Docs at `http://127.0.0.1:8000/docs`.

## Raspberry Pi (real hardware — only after wiring + calibration, see HARDWARE.md)
```
pip install -r requirements.txt -r requirements-pi.txt
cp backend/hardware/hardware_config.example.json backend/hardware/hardware_config.json   # fill every null, calibrated=true
export SPD_HARDWARE_MODE=real SPD_HARDWARE_CONFIG=$PWD/backend/hardware/hardware_config.json
cd backend && uvicorn main:app --host 127.0.0.1 --port 8000
```
Until a slot is recovered (`POST /api/device/slots/{n}/recover`) it will not dispense.

## Environment variables
| Variable | Owner | Meaning |
|---|---|---|
| `SPD_HARDWARE_MODE` | core | `mock` (default) / `real` |
| `SPD_HARDWARE_CONFIG` | core | hardware JSON path (real mode) |
| `SPD_DATA_FILE`, `SPD_SLOT_STATE_FILE` | core | data.json and per-slot state locations |
| `SPD_MAX_LATE_SECONDS`, `SPD_MAX_EARLY_SECONDS` | core | scheduled-dose window (default 300) |
| `PILL_HOST`, `PILL_PORT`, `PILL_CORS_ORIGINS`, `PILL_LOG_LEVEL`, `PILL_FRONTEND_DIST` | API | API only |

Timezone is fixed to `Africa/Cairo`.

## Docs
`FINAL_INTEGRATION_REPORT.md` (results, contract, event schema) · `HARDWARE.md` · `INTEGRATION_AUDIT_REPORT.md` (Phase 1 + corrected hardware addendum) · `INTEGRATION_REPORT.md` (Developer 1 original, superseded notes inside).
