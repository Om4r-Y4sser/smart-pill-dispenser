# HARDWARE.md — Smart Pill Dispenser (3 fixed slots, 3 independent motors)

> **Status: NOT physically verified.** Everything below describes what the software does and what must be
> checked on the real device. The automated tests use `MockHardware` and a recording `FakeGPIO`; they prove
> the software drives the intended pins in the intended order, **not** that a shaft turned or a pill dropped.
> This is an educational prototype. It is not a medical device, and the software stop is **not** a certified
> or safety-rated emergency stop.

## 1. Architecture

| Slot | Medication (example) | Mechanism | Motor | Driver |
|---|---|---|---|---|
| 1 | Panadol | own 3D-printed rotary mechanism | own 28BYJ-48 5 V geared unipolar stepper | own ULN2003 board |
| 2 | Augmentin | own mechanism | own 28BYJ-48 | own ULN2003 |
| 3 | Pectol | own mechanism | own 28BYJ-48 | own ULN2003 |

* Exactly three fixed slots. No shared carousel, no shared motor, no homing to a slot. The API rejects any other slot (422).
* One 360° revolution of a slot's mechanism = one pill. `quantity_per_dose` = number of revolutions of **that slot's motor only**.
* Only the motor of the requested slot is energised. One motor at a time (process-wide lock + controller motion lock); simultaneous dispensing is not supported until verified on the real device.
* Layering: `API → services/dispensing_service (authoritative) → hardware (MotorController → 3 × StepperMotor)`. The API never imports GPIO or a driver (enforced by `test_integration.py`).
* `hardware/stepper_motor.py` is one reusable motor class instantiated three times; `hardware/motor_controller.py` owns the bank; `hardware/mock_hardware.py` implements the same interface with no GPIO.

## 2. Step sequences (ULN2003 inputs are active-HIGH; pin order IN1..IN4)

Full step (4 phases, two coils on): `1100 → 0110 → 0011 → 1001`
Half step (8 phases): `1000 → 1100 → 0100 → 0110 → 0010 → 0011 → 0001 → 1001`

* `direction` only selects forward or reverse traversal of the sequence. Which way the shaft turns depends on wiring/mounting — verify it.
* Coils are always released (all four inputs LOW) after a run, after an error and on stop, to avoid heating and holding current.
* Steps are counted, never timed. `steps_per_revolution` and `step_delay_s` come from configuration. **2048 (full) / 4096 (half) are nominal only** and are never hard-coded as exact; measure every motor and calibrate.

## 3. Position model (open loop)

There are no encoders and no pill sensor in the current design. The software distinguishes:

* **commanded** — steps the software issued (`commanded_steps`);
* **assumed** — per-slot readiness `ready` / `position_unknown` / `in_progress`, persisted atomically (`slot_state.json`, next to the data file or `SPD_SLOT_STATE_FILE`);
* **verified** — never, unless an optional per-slot `pill_sensor` is configured. Without it every result carries `verified: null` / `verification: "none"`.

A dose status of `dispensed` means *the commanded cycle completed*, not that a pill was released and not that it was taken (`taken` only after the user confirms).

A slot becomes `position_unknown` after: an interrupted cycle, a stop during a cycle, a motor/GPIO error, a power loss or crash mid-cycle (state file still says `in_progress`), an unreadable state file, a calibration rotation, and on first use. It never resumes automatically.

## 4. Per-slot recovery (operator attested)

`POST /api/device/slots/{slot}/recover` with `{"confirm_aligned": true, "note": "..."}` after you physically checked/aligned **that** slot's mechanism. It affects only that slot, refuses while that slot is running, refuses an uncalibrated motor, and answers `verified: false` — the software cannot confirm the alignment.

## 5. Configuration (never in code)

Environment (core): `SPD_HARDWARE_MODE` = `mock` (default) | `real`; `SPD_HARDWARE_CONFIG` = path to JSON; `SPD_DATA_FILE`; `SPD_SLOT_STATE_FILE`.
Template: `backend/hardware/hardware_config.example.json` — **every pin is `null`**; the controller rejects it as-is. No GPIO assignment, Raspberry Pi model or pin mapping is assumed anywhere.

Real mode refuses to move anything unless: mode is `real`, the JSON is valid, `"enabled": true`, `pin_numbering` is `BCM` or `BOARD`, every motor has 4 unique integer pins, **no pin is used twice across motors/sensors/alerts**, and the motor has `calibrated: true`. There is no silent fallback to mock; unconfigured real mode reports `offline`.

## 6. Calibration procedure (do with the pill path empty, no medication loaded)

1. Wire one slot (ULN2003 IN1..IN4 → four GPIO pins you chose); write them in your config; leave `calibrated: false`.
2. `cd backend && python -m hardware.calibrate --slot N --steps S --yes-rotate` rotates that motor `S` steps (real mode only). It always leaves the slot `position_unknown`.
3. Adjust `S` until exactly one mechanism revolution is achieved **under load**, repeat several times for repeatability, note the step count.
4. Put the value in `steps_per_revolution`, tune `step_delay_s` (slow first; no skipped steps), confirm `direction`, set `calibrated: true`.
5. Align the mechanism at rest, then recover the slot via the API. Repeat per slot. Re-calibrate after any mechanical change.

## 7. Power and wiring assumptions (to verify)

* 28BYJ-48 is a 5 V motor; three motors can draw considerably more than a Raspberry Pi 3B 5 V rail should supply. Assumed: an **external 5 V supply** sized for the worst case (only one motor runs at a time) with **common ground** between supply, ULN2003 boards and the Pi.
* GPIO outputs are 3.3 V logic into ULN2003 inputs; verify your boards accept it.
* The software releases all outputs on stop/shutdown, but if the process or the Pi dies the driver inputs may stay in their last state. Provide a physical power switch.
* Pin choices (including avoiding boot-sensitive pins) are the integrator's responsibility; the software only checks uniqueness and type.

## 8. Physical verification checklist (all **NOT DONE**)

- [ ] Each slot's four pins drive the correct ULN2003 inputs; no cross-wiring between slots (move one slot at a time, observe which motor turns).
- [ ] Per-motor calibration: steps per revolution measured under load, repeatable.
- [ ] Direction verified per mechanism; full vs half step behaviour compared (torque, noise, skipped steps).
- [ ] Exactly one pill released per revolution for each medication form used; behaviour with jams/empty slot.
- [ ] Software stop (`/api/device/emergency-stop`) actually de-energises all coils on the Pi; timing measured.
- [ ] Power-loss/restart mid-cycle: slot comes back `position_unknown` and is refused until recovered.
- [ ] Power supply holds under load without Pi brown-out.
- [ ] Thermal check after repeated cycles.
- [ ] If a pill sensor is added later: wiring, polarity, debounce, false positives/negatives.

## 9. Limitations

Open-loop, no pill detection, one process, no safety certification, no authentication on the API (keep it on a trusted network / `127.0.0.1`), JSON storage, unverified on real GPIO (`RPi.GPIO` is imported lazily and only in real mode).
