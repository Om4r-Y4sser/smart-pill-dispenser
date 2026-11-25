"""Hardware simulation tests: MockHardware as three independent slot motors (no GPIO at all)."""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hardware.mock_hardware import MockFailures, MockHardware  # noqa: E402
from hardware.slots import FIXED_SLOTS, SlotTracker  # noqa: E402


@pytest.mark.parametrize("slot", FIXED_SLOTS)
def test_each_slot_activates_only_its_own_motor(slot):
    hw = MockHardware(steps_per_revolution=100)
    result = hw.dispense_slot(slot, 1)
    assert result.completed and result.motion_started and result.verified is None
    assert hw.activation_log == [slot]
    assert {s: n for s, n in hw.activations.items() if n} == {slot: 1}
    assert hw.commanded_steps[slot] == 100 and sum(hw.commanded_steps.values()) == 100


def test_quantity_is_that_many_revolutions_of_the_same_motor():
    hw = MockHardware(steps_per_revolution=50)
    result = hw.dispense_slot(2, 3)
    assert result.commanded_steps == result.executed_steps == 150 and hw.activations[2] == 1


@pytest.mark.parametrize("slot,quantity", [(0, 1), (4, 1), (-1, 1), (True, 1), (1, 0), (1, -1), (1, True), (1, "1")])
def test_invalid_input_activates_no_motor(slot, quantity):
    hw = MockHardware()
    result = hw.dispense_slot(slot, quantity)
    assert not result.motion_started and not result.completed and result.error
    assert hw.activation_log == []


def test_there_are_exactly_three_slots_and_no_shared_motor():
    hw = MockHardware()
    assert hw.slots() == (1, 2, 3) == FIXED_SLOTS
    assert set(hw.get_status()["slots"]) == {1, 2, 3}
    assert hw.get_status()["position_feedback"] is False


@pytest.mark.parametrize("failing", FIXED_SLOTS)
@pytest.mark.parametrize("flag,code", [("motor_fails", "hardware_failure"), ("interrupted", "interrupted")])
def test_failure_injected_on_one_slot_leaves_the_others_untouched(failing, flag, code):
    hw = MockHardware()
    hw.simulate(**{flag: True}, only_slots={failing})
    result = hw.dispense_slot(failing, 1)
    assert result.completed is False and result.code == code and result.motion_started is True
    assert hw.is_slot_ready(failing)[0] is False
    assert hw.dispense_slot(failing, 1).code == "slot_not_ready"            # no automatic resume
    for other in set(FIXED_SLOTS) - {failing}:
        assert hw.is_slot_ready(other)[0] is True
        assert hw.dispense_slot(other, 1).completed is True


def test_hardware_error_blocks_without_starting_motion():
    hw = MockHardware()
    hw.simulate(hardware_error=True)
    result = hw.dispense_slot(1, 1)
    assert result.code == "hardware_unavailable" and not result.motion_started and hw.activation_log == []
    assert hw.get_status()["state"] == "error"
    hw.reset_failures()
    assert hw.dispense_slot(1, 1).completed is True and hw.get_status()["state"] == "idle"


def test_unknown_failure_switch_is_rejected():
    with pytest.raises(AttributeError):
        MockHardware().simulate(no_such_switch=True)


def test_pill_sensor_variants_and_default_unverified():
    assert MockHardware().dispense_slot(1, 1).verified is None
    sensor = MockHardware(pill_sensor=True)
    assert sensor.dispense_slot(1, 1).verified is True
    sensor.simulate(pill_not_detected=True, only_slots={2})
    assert sensor.dispense_slot(1, 1).verified is True
    missing = sensor.dispense_slot(2, 1)
    assert missing.completed is True and missing.verified is False


def test_recovery_is_per_slot_and_required_after_failure():
    hw = MockHardware()
    hw.simulate(motor_fails=True, only_slots={1, 3})
    hw.dispense_slot(1, 1); hw.dispense_slot(3, 1)
    hw.reset_failures()
    ok, _ = hw.confirm_slot_recovered(1, "aligned by hand")
    assert ok and hw.dispense_slot(1, 1).completed is True
    assert hw.is_slot_ready(3)[0] is False                 # recovering slot 1 did not recover slot 3
    assert hw.confirm_slot_recovered(9)[0] is False


def test_tracker_default_not_ready_requires_recovery_first():
    hw = MockHardware(tracker=SlotTracker(FIXED_SLOTS, default_ready=False, default_reason="first use"))
    assert hw.dispense_slot(1, 1).code == "slot_not_ready" and hw.activation_log == []
    hw.confirm_slot_recovered(1)
    assert hw.dispense_slot(1, 1).completed is True


def test_stop_mid_cycle_interrupts_only_the_active_slot():
    box = {}
    hw = MockHardware(motion_hook=lambda slot: box.setdefault("stopped", box["hw"].stop()))
    box["hw"] = hw
    result = hw.dispense_slot(2, 1)
    assert box["stopped"] == [2]
    assert result.interrupted and not result.completed and result.code == "interrupted"
    assert hw.is_slot_ready(2)[0] is False
    assert hw.is_slot_ready(1)[0] and hw.is_slot_ready(3)[0]


def test_stop_when_idle_is_harmless_and_recorded():
    hw = MockHardware()
    assert hw.stop() == [] and hw.count_calls("stop") == 1
    assert all(hw.is_slot_ready(s)[0] for s in FIXED_SLOTS)


def test_motors_never_run_simultaneously_under_concurrency():
    state = {"running": 0, "max": 0}
    guard = threading.Lock()

    def hook(slot):
        with guard:
            state["running"] += 1
            state["max"] = max(state["max"], state["running"])
        threading.Event().wait(0.01)
        with guard:
            state["running"] -= 1

    hw = MockHardware(motion_hook=hook)
    threads = [threading.Thread(target=hw.dispense_slot, args=(slot, 1)) for slot in (1, 2, 3) * 4]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert state["max"] == 1                                # one motor at a time
    assert sorted(hw.activation_log) == sorted([1, 2, 3] * 4)
    assert hw.activations == {1: 4, 2: 4, 3: 4}


def test_calls_log_records_dispense_and_stop_only():
    hw = MockHardware()
    hw.dispense_slot(1, 1); hw.stop(); hw.get_status(); hw.is_slot_ready(1)
    assert [c[0] for c in hw.calls] == ["dispense_slot", "stop"]
