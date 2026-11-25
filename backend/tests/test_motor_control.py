"""Motor control tests: the REAL stepper driver and MotorController code against a fake GPIO.

No physical hardware is touched: ``FakeGPIO`` records every pin write. The pin numbers below are
arbitrary TEST values, not a wiring proposal. These tests prove the software drives the intended
pins in the intended sequence; they cannot prove that a real shaft turned or a pill dropped.
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hardware import calibrate  # noqa: E402
from hardware.motor_controller import MotorController  # noqa: E402
from hardware.slots import FIXED_SLOTS, SlotStateStore  # noqa: E402
from hardware.stepper_motor import (FULL_STEP_SEQUENCE, HALF_STEP_SEQUENCE, SEQUENCES,  # noqa: E402
                                    StepperMotor, motor_config_errors)

PINS = {1: [10, 11, 12, 13], 2: [20, 21, 22, 23], 3: [30, 31, 32, 33]}   # test values only


class FakeGPIO:
    BCM, BOARD, OUT, IN = "BCM", "BOARD", "OUT", "IN"
    HIGH, LOW = 1, 0
    PUD_UP, PUD_DOWN, PUD_OFF = "up", "down", "off"

    def __init__(self):
        self.writes = []        # (pin, level) in order
        self.setups = {}
        self.inputs = {}
        self.cleaned = False
        self.fail_after_writes = None
        self.mode = None

    def setmode(self, mode):
        self.mode = mode

    def setup(self, pin, mode, initial=None, pull_up_down=None):
        self.setups[pin] = mode

    def output(self, pin, level):
        if self.setups.get(pin) != self.OUT:
            raise RuntimeError(f"pin {pin} not configured as output")
        if self.fail_after_writes is not None and len(self.writes) >= self.fail_after_writes:
            raise OSError("simulated GPIO failure /home/pi/secret")
        self.writes.append((pin, level))

    def input(self, pin):
        value = self.inputs.get(pin, self.LOW)
        return value(self) if callable(value) else value

    def cleanup(self, *args):
        self.cleaned = True

    def pins_written(self):
        return {pin for pin, _ in self.writes}

    def phases(self, pins):
        """Coil patterns applied to ``pins`` (groups of 4 writes), excluding the final release."""
        mine = [level for pin, level in self.writes if pin in pins]
        groups = [tuple(mine[i:i + 4]) for i in range(0, len(mine), 4)]
        return groups


def motor_cfg(slot, **overrides):
    cfg = {"pins": PINS[slot], "mode": "half", "steps_per_revolution": 16, "step_delay_s": 0.001,
           "direction": "forward", "calibrated": True, "pill_sensor": None}
    cfg.update(overrides)
    return cfg


def full_config(per_slot=None):
    per_slot = per_slot or {}
    config = {"enabled": True, "pin_numbering": "BCM",
              "motors": {str(s): motor_cfg(s, **per_slot.get(s, {})) for s in FIXED_SLOTS}}
    return config


def make_ctl(config=None, gpio=None, recovered=True, store=None, sleep=lambda s: None):
    gpio = gpio or FakeGPIO()
    ctl = MotorController(config=config or full_config(), gpio=gpio, sleep=sleep, state_store=store)
    if recovered:
        for slot in FIXED_SLOTS:
            ctl._tracker.confirm_recovered(slot)
    return ctl, gpio


# ------------------------------------------------------------------ step sequences
def test_full_step_sequence_two_coils_in_ring_order():
    assert len(FULL_STEP_SEQUENCE) == 4
    assert all(sum(p) == 2 for p in FULL_STEP_SEQUENCE)
    for i, pattern in enumerate(FULL_STEP_SEQUENCE):  # each step rotates the pair by one coil
        nxt = FULL_STEP_SEQUENCE[(i + 1) % 4]
        assert nxt == pattern[-1:] + pattern[:-1]


def test_half_step_sequence_alternates_one_and_two_coils_and_contains_full_steps():
    assert len(HALF_STEP_SEQUENCE) == 8
    assert [sum(p) for p in HALF_STEP_SEQUENCE] == [1, 2, 1, 2, 1, 2, 1, 2]
    assert HALF_STEP_SEQUENCE[1::2] == FULL_STEP_SEQUENCE
    for i, pattern in enumerate(HALF_STEP_SEQUENCE):  # exactly one coil changes between half steps
        nxt = HALF_STEP_SEQUENCE[(i + 1) % 8]
        assert sum(a != b for a, b in zip(pattern, nxt)) == 1


@pytest.mark.parametrize("mode", ["full", "half"])
def test_run_steps_applies_the_sequence_in_order_and_counts_commanded_steps(mode):
    gpio = FakeGPIO()
    motor = StepperMotor(1, motor_cfg(1, mode=mode), gpio, sleep=lambda s: None)
    motor.initialize()
    executed, interrupted = motor.run_steps(10, threading.Event())
    seq = SEQUENCES[mode]
    expected = [seq[(i + 1) % len(seq)] for i in range(10)]
    assert (executed, interrupted) == (10, False)
    assert gpio.phases(PINS[1])[:10] == expected
    assert gpio.phases(PINS[1])[10] == (0, 0, 0, 0)          # coils released afterwards
    assert len(gpio.writes) == 4 * 10 + 4


def test_reverse_direction_walks_the_sequence_backwards():
    gpio = FakeGPIO()
    motor = StepperMotor(1, motor_cfg(1, direction="reverse"), gpio, sleep=lambda s: None)
    motor.initialize()
    motor.run_steps(4, threading.Event())
    seq = HALF_STEP_SEQUENCE
    assert gpio.phases(PINS[1])[:4] == [seq[(-i - 1) % 8] for i in range(4)]


def test_phase_is_continuous_across_runs():
    one, two = FakeGPIO(), FakeGPIO()
    a = StepperMotor(1, motor_cfg(1), one, sleep=lambda s: None)
    b = StepperMotor(1, motor_cfg(1), two, sleep=lambda s: None)
    a.initialize(); b.initialize()
    a.run_steps(6, threading.Event())
    b.run_steps(3, threading.Event()); b.run_steps(3, threading.Event())
    keep = lambda g: [p for p in g.phases(PINS[1]) if p != (0, 0, 0, 0)]  # noqa: E731
    assert keep(one) == keep(two)


def test_steps_per_revolution_and_delay_are_configuration_not_constants():
    sleeps = []
    gpio = FakeGPIO()
    motor = StepperMotor(2, motor_cfg(2, steps_per_revolution=1234, step_delay_s=0.0042), gpio, sleeps.append)
    motor.initialize()
    assert motor.steps_per_revolution == 1234  # neither 2048 nor 4096 is baked in
    motor.run_steps(5, threading.Event())
    assert sleeps == [0.0042] * 5


def test_outputs_released_and_error_propagates_when_gpio_fails_mid_run():
    gpio = FakeGPIO()
    motor = StepperMotor(1, motor_cfg(1), gpio, sleep=lambda s: None)
    motor.initialize()
    gpio.fail_after_writes = 12                      # fails during the 4th phase
    with pytest.raises(OSError):
        motor.run_steps(10, threading.Event())
    gpio.fail_after_writes = None
    motor.release()
    assert gpio.writes[-4:] == [(p, 0) for p in PINS[1]]


def test_stop_event_interrupts_and_releases():
    gpio = FakeGPIO()
    motor = StepperMotor(1, motor_cfg(1), gpio, sleep=lambda s: None)
    motor.initialize()
    event = threading.Event()
    count = {"n": 0}

    def on_step():
        count["n"] += 1
        if count["n"] == 3:
            event.set()

    executed, interrupted = motor.run_steps(100, event, on_step=on_step)
    assert (executed, interrupted) == (3, True)
    assert gpio.writes[-4:] == [(p, 0) for p in PINS[1]]
    before = len(gpio.writes)
    assert motor.run_steps(5, event) == (0, True)      # already stopped: nothing is energised
    assert all(level == 0 for _, level in gpio.writes[before:])


def test_a_motor_only_ever_writes_its_own_pins():
    gpio = FakeGPIO()
    motor = StepperMotor(3, motor_cfg(3), gpio, sleep=lambda s: None)
    motor.initialize()
    motor.run_steps(20, threading.Event())
    assert gpio.pins_written() == set(PINS[3])


@pytest.mark.parametrize("override", [
    {"pins": [1, 2, 3]}, {"pins": [1, 2, 3, 3]}, {"pins": [1, 2, 3, "4"]}, {"pins": [1, 2, 3, True]}, {"pins": None},
    {"mode": "quarter"}, {"steps_per_revolution": 0}, {"steps_per_revolution": 2048.0}, {"steps_per_revolution": None},
    {"step_delay_s": 0}, {"step_delay_s": -1}, {"step_delay_s": True}, {"step_delay_s": None},
    {"direction": "cw"}, {"calibrated": "yes"}, {"calibrated": None}])
def test_motor_config_validation(override):
    assert motor_config_errors(1, motor_cfg(1, **override))
    with pytest.raises(ValueError):
        StepperMotor(1, motor_cfg(1, **override), FakeGPIO())


def test_valid_motor_config_has_no_errors():
    assert motor_config_errors(1, motor_cfg(1)) == []
    assert motor_config_errors(2, "nope")


# ------------------------------------------------------------------ controller: configuration
def test_unconfigured_real_hardware_refuses_everything_and_imports_no_gpio():
    ctl = MotorController(config=None, sleep=lambda s: None)
    result = ctl.dispense_slot(1, 1)
    assert result.motion_started is False and result.code == "hardware_unavailable"
    status = ctl.get_status()
    assert status["available"] is False and status["configured"] is False and status["state"] == "offline"
    assert "RPi" not in sys.modules and "RPi.GPIO" not in sys.modules


def test_disabled_or_incomplete_configuration_never_moves_a_motor():
    gpio = FakeGPIO()
    disabled = full_config()
    disabled["enabled"] = False
    ctl, _ = make_ctl(disabled, gpio)
    assert ctl.dispense_slot(1, 1).motion_started is False and gpio.writes == []
    missing = full_config()
    del missing["motors"]["2"]
    ctl, _ = make_ctl(missing, gpio)
    assert any("motors.2" in e for e in ctl.configuration_errors())
    assert ctl.dispense_slot(1, 1).motion_started is False and gpio.writes == []   # one bad motor blocks all


def test_example_template_is_rejected_as_is():
    template = Path(__file__).resolve().parents[1] / "hardware" / "hardware_config.example.json"
    config = json.loads(template.read_text(encoding="utf-8"))
    ctl = MotorController(config=config, gpio=FakeGPIO(), sleep=lambda s: None)
    assert ctl.configuration_errors()
    assert ctl.dispense_slot(1, 1).motion_started is False


def test_design_has_exactly_three_slots():
    config = full_config()
    config["motors"]["4"] = motor_cfg(1, pins=[40, 41, 42, 43])
    ctl, _ = make_ctl(config)
    assert any("motors.4" in e for e in ctl.configuration_errors())
    assert FIXED_SLOTS == (1, 2, 3)


@pytest.mark.parametrize("make_conflict", [
    lambda c: c["motors"]["2"].update(pins=[10, 21, 22, 23]),                                   # motor/motor
    lambda c: c["motors"]["1"].update(pill_sensor={"pin": 20, "active_level": "high", "pull": "off", "confirm_timeout_s": 1}),
    lambda c: c.update(alerts={"buzzer_pin": 31, "led_ok_pin": None}),
])
def test_a_gpio_pin_may_not_be_shared_between_motors_sensors_or_alerts(make_conflict):
    config = full_config()
    make_conflict(config)
    ctl, gpio = make_ctl(config)
    assert any("assigned to both" in e for e in ctl.configuration_errors())
    assert ctl.dispense_slot(1, 1).motion_started is False and gpio.writes == []


def test_hardware_config_error_messages_do_not_leak_paths(monkeypatch, tmp_path):
    from hardware import load_hardware_config
    monkeypatch.setenv("SPD_HARDWARE_CONFIG", str(tmp_path / "missing" / "hw.json"))
    config, error = load_hardware_config()
    assert config is None and str(tmp_path) not in error and "hw.json" not in error


# ------------------------------------------------------------------ controller: independent motors
@pytest.mark.parametrize("slot", [1, 2, 3])
def test_slot_n_activates_motor_n_only(slot):
    ctl, gpio = make_ctl()
    result = ctl.dispense_slot(slot, 1)
    assert result.completed is True and result.motion_started is True and result.verified is None
    assert gpio.pins_written() == set(PINS[slot])                      # no other motor's pin was written
    for other in set(FIXED_SLOTS) - {slot}:
        assert gpio.pins_written().isdisjoint(PINS[other])
    assert len(gpio.writes) == 4 * (16 + 1)


def test_all_pins_are_configured_as_outputs_at_initialisation():
    ctl, gpio = make_ctl()
    ctl.dispense_slot(1, 1)
    assert set(gpio.setups) == {p for pins in PINS.values() for p in pins}
    assert all(mode == FakeGPIO.OUT for mode in gpio.setups.values()) and gpio.mode == "BCM"


def test_every_motor_uses_its_own_calibration():
    config = full_config({1: {"steps_per_revolution": 8, "mode": "full"},
                            2: {"steps_per_revolution": 16, "mode": "half"},
                            3: {"steps_per_revolution": 24, "mode": "half", "direction": "reverse"}})
    ctl, gpio = make_ctl(config)
    results = {slot: ctl.dispense_slot(slot, 2) for slot in FIXED_SLOTS}
    assert [results[s].commanded_steps for s in FIXED_SLOTS] == [16, 32, 48]       # quantity x own steps/rev
    assert [results[s].executed_steps for s in FIXED_SLOTS] == [16, 32, 48]
    assert gpio.phases(PINS[1])[0] in FULL_STEP_SEQUENCE and gpio.phases(PINS[2])[0] in HALF_STEP_SEQUENCE
    assert gpio.phases(PINS[3])[0] == HALF_STEP_SEQUENCE[(-1) % 8]                    # reverse direction


@pytest.mark.parametrize("slot,quantity", [(0, 1), (4, 1), (-1, 1), (True, 1), ("1", 1), (1, 0), (1, -2), (1, True), (1, 1.0)])
def test_invalid_slot_or_quantity_never_moves_anything(slot, quantity):
    ctl, gpio = make_ctl()
    result = ctl.dispense_slot(slot, quantity)
    assert result.motion_started is False and result.completed is False and result.error
    assert gpio.writes == []


def test_only_one_motor_may_run_at_a_time():
    seen = {}
    holder = {}

    def sleeping(_):
        if "second" not in seen:
            seen["second"] = holder["ctl"].dispense_slot(2, 1)

    ctl, gpio = make_ctl(sleep=sleeping)
    holder["ctl"] = ctl
    first = ctl.dispense_slot(1, 1)
    assert first.completed is True
    assert seen["second"].code == "busy" and seen["second"].motion_started is False
    assert gpio.pins_written() == set(PINS[1])


def test_motor_failure_marks_only_that_slot_unknown_and_never_reports_completion():
    ctl, gpio = make_ctl()
    gpio.fail_after_writes = 12
    result = ctl.dispense_slot(2, 1)
    gpio.fail_after_writes = None
    assert result.completed is False and result.code == "hardware_failure" and result.motion_started is True
    assert "secret" not in (result.error or "") and "OSError" not in (result.error or "")
    assert ctl.is_slot_ready(2)[0] is False
    assert ctl.is_slot_ready(1)[0] is True and ctl.is_slot_ready(3)[0] is True
    assert ctl.dispense_slot(2, 1).code == "slot_not_ready"


def test_stop_during_a_cycle_interrupts_releases_outputs_and_marks_slot_unknown():
    holder, stops, count = {}, [], {"n": 0}

    def sleeping(_):
        count["n"] += 1
        if count["n"] == 3:
            stops.append(holder["ctl"].stop())

    ctl, gpio = make_ctl(sleep=sleeping)
    holder["ctl"] = ctl
    result = ctl.dispense_slot(3, 1)
    assert stops == [[3]]
    assert result.interrupted is True and result.completed is False and result.executed_steps == 3
    assert result.code == "interrupted"
    assert gpio.writes[-4:] == [(p, 0) for p in PINS[3]]
    high = {pin for pin, level in gpio.writes if level == 1}
    assert high and high <= set(PINS[3])                          # only motor 3 was ever energised
    assert ctl.is_slot_ready(3)[0] is False and ctl.is_slot_ready(1)[0] and ctl.is_slot_ready(2)[0]


def test_stop_when_idle_releases_everything_and_reports_nothing_interrupted():
    ctl, gpio = make_ctl()
    ctl.dispense_slot(1, 1)
    gpio.writes.clear()
    assert ctl.stop() == []
    assert gpio.pins_written() == {p for pins in PINS.values() for p in pins}
    assert all(level == 0 for _, level in gpio.writes)
    assert all(ctl.is_slot_ready(s)[0] for s in FIXED_SLOTS)


def test_stop_from_another_thread_interrupts_a_running_cycle():
    started, release = threading.Event(), threading.Event()

    def sleeping(_):
        started.set()
        release.wait(2)

    ctl, gpio = make_ctl(config=full_config({1: {"steps_per_revolution": 50}}), sleep=sleeping)
    box = {}
    worker = threading.Thread(target=lambda: box.update(result=ctl.dispense_slot(1, 1)))
    worker.start()
    assert started.wait(2)
    assert ctl.stop() == [1]                    # does not wait for the motion lock
    release.set()
    worker.join(5)
    assert box["result"].interrupted is True and box["result"].executed_steps < 50
    assert gpio.writes[-4:] == [(p, 0) for p in PINS[1]]
    assert ctl.is_slot_ready(1)[0] is False


# ------------------------------------------------------------------ readiness, recovery, persistence
def test_first_use_requires_operator_recovery_per_slot():
    ctl, gpio = make_ctl(recovered=False)
    assert ctl.dispense_slot(1, 1).code == "slot_not_ready" and gpio.writes == []
    ok, _ = ctl.confirm_slot_recovered(1, "checked by hand")
    assert ok is True
    assert ctl.dispense_slot(1, 1).completed is True
    assert ctl.dispense_slot(2, 1).code == "slot_not_ready"            # slot 2 still unrecovered
    assert gpio.pins_written() == set(PINS[1])


def test_uncalibrated_motor_never_dispenses_and_cannot_be_recovered():
    ctl, gpio = make_ctl(full_config({2: {"calibrated": False}}), recovered=False)
    ctl._tracker.confirm_recovered(2)                         # even if the tracker says ready ...
    result = ctl.dispense_slot(2, 1)
    assert result.code == "slot_not_ready" and "calibrated" in result.error and gpio.writes == []
    ok, message = ctl.confirm_slot_recovered(2)
    assert ok is False and "calibrated" in message


def test_recovery_is_refused_while_the_slot_is_running():
    holder, box = {}, {}

    def sleeping(_):
        if "r" not in box:
            box["r"] = holder["ctl"].confirm_slot_recovered(1)

    ctl, _ = make_ctl(sleep=sleeping)
    holder["ctl"] = ctl
    ctl.dispense_slot(1, 1)
    assert box["r"][0] is False and "running" in box["r"][1]


def test_cycle_state_is_persisted_before_motion_and_survives_power_loss(tmp_path):
    state_file = tmp_path / "slot_state.json"
    seen = {}

    def peek(_):
        seen.setdefault("during", json.loads(state_file.read_text())["slots"]["1"]["state"])

    ctl, _ = make_ctl(store=SlotStateStore(state_file), sleep=peek)
    ctl.dispense_slot(1, 1)
    assert seen["during"] == "in_progress"                                        # written BEFORE the first step
    assert json.loads(state_file.read_text())["slots"]["1"]["state"] == "ready"   # after a completed cycle
    # simulate power loss in the middle of a cycle: file still says in_progress
    data = json.loads(state_file.read_text())
    data["slots"]["2"]["state"] = "in_progress"
    state_file.write_text(json.dumps(data))
    restarted = MotorController(config=full_config(), gpio=FakeGPIO(), sleep=lambda s: None,
                                state_store=SlotStateStore(state_file))
    assert restarted.is_slot_ready(1)[0] is True
    ready, reason = restarted.is_slot_ready(2)
    assert ready is False and "unknown" in reason
    assert json.loads(state_file.read_text())["slots"]["2"]["state"] == "position_unknown"


def test_unreadable_state_file_makes_every_slot_unknown(tmp_path):
    state_file = tmp_path / "slot_state.json"
    state_file.write_text("{broken")
    ctl = MotorController(config=full_config(), gpio=FakeGPIO(), sleep=lambda s: None,
                          state_store=SlotStateStore(state_file))
    assert not any(ctl.is_slot_ready(s)[0] for s in FIXED_SLOTS)


def test_motor_does_not_move_if_the_cycle_start_cannot_be_persisted(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    ctl, gpio = make_ctl(store=SlotStateStore(blocker / "slot_state.json"), recovered=False)  # parent is a file -> save fails
    ctl._tracker._states[1]["state"] = "ready"
    result = ctl.dispense_slot(1, 1)
    assert result.code == "state_error" and result.motion_started is False and gpio.writes == []


# ------------------------------------------------------------------ optional pill sensor / verification
def sensor_config(**sensor):
    base = {"pin": 90, "active_level": "high", "pull": "down", "confirm_timeout_s": 0.01}
    base.update(sensor)
    return full_config({1: {"pill_sensor": base}})


def test_without_sensor_the_result_is_never_verified():
    ctl, _ = make_ctl()
    result = ctl.dispense_slot(1, 1)
    assert result.completed is True and result.verified is None
    assert ctl.get_status()["pill_sensor_available"] is False


def test_pill_sensor_detection_missing_pill_and_stuck_sensor():
    gpio = FakeGPIO()
    ctl, _ = make_ctl(sensor_config(), gpio)
    steps = {"n": 0}
    original = gpio.output

    def counting(pin, level):
        original(pin, level)
        if pin == PINS[1][0]:
            steps["n"] += 1

    gpio.output = counting
    gpio.inputs[90] = lambda g: 1 if steps["n"] >= 5 else 0         # pill passes during the cycle
    assert ctl.dispense_slot(1, 1).verified is True
    gpio.inputs[90] = 0                                              # nothing detected
    missing = ctl.dispense_slot(1, 1)
    assert missing.completed is True and missing.verified is False
    gpio.inputs[90] = 1                                              # stuck active: refuse, do not move
    gpio.writes.clear()
    stuck = ctl.dispense_slot(1, 1)
    assert stuck.code == "sensor_fault" and stuck.motion_started is False and gpio.writes == []


# ------------------------------------------------------------------ status, cleanup, calibration tool
def test_status_describes_three_independent_open_loop_slots():
    ctl, _ = make_ctl()
    status = ctl.get_status()
    assert status["mode"] == "real" and status["available"] is True and status["position_feedback"] is False
    assert set(status["slots"]) == {1, 2, 3} and "open-loop" in status["position_basis"]
    for slot, info in status["slots"].items():
        assert info["motor"] == slot and info["calibrated"] is True and info["steps_per_revolution"] == 16
        assert "pins" not in info


def test_cleanup_releases_outputs_and_gpio_and_allows_reinitialisation():
    ctl, gpio = make_ctl()
    ctl.dispense_slot(1, 1)
    gpio.writes.clear()
    ctl.cleanup()
    assert gpio.cleaned is True and ctl.get_status()["initialized"] is False
    assert {p for p, level in gpio.writes if level == 0} == set(PINS[1]) | set(PINS[2]) | set(PINS[3])
    assert ctl.dispense_slot(2, 1).completed is True


def test_calibration_rotate_moves_one_motor_even_if_uncalibrated_and_leaves_slot_unknown():
    ctl, gpio = make_ctl(full_config({2: {"calibrated": False}}), recovered=False)
    result = ctl.calibration_rotate(2, 7)
    assert result.completed is True and result.executed_steps == 7 and gpio.pins_written() == set(PINS[2])
    assert ctl.is_slot_ready(2)[0] is False
    assert ctl.calibration_rotate(9, 5).motion_started is False and ctl.calibration_rotate(1, 0).motion_started is False


def test_calibration_cli_refuses_without_real_mode_or_explicit_flag(monkeypatch):
    monkeypatch.delenv("SPD_HARDWARE_MODE", raising=False)
    assert calibrate.main(["--slot", "1", "--steps", "10", "--yes-rotate"]) == 2
    monkeypatch.setenv("SPD_HARDWARE_MODE", "real")
    assert calibrate.main(["--slot", "1", "--steps", "10"]) == 2
