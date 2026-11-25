"""Operator calibration tool for ONE slot motor (real hardware only).

    SPD_HARDWARE_MODE=real SPD_HARDWARE_CONFIG=<config.json> \\
        python -m hardware.calibrate --slot 1 --steps 4096 --yes-rotate

It rotates only the chosen slot's motor by the given number of COMMANDED steps so you can
measure how far the output shaft really turned (under mechanical load), adjust
``steps_per_revolution`` in the config and repeat. The slot is left position-unknown
afterwards; re-align the mechanism and confirm recovery for that slot (API
``POST /api/device/slots/<n>/recover``).

Never run this with medication loaded. It moves a real motor.
"""
from __future__ import annotations

import argparse
import logging
import sys
from typing import List, Optional

from . import get_hardware_mode
from .motor_controller import MotorController


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Rotate one slot motor by N commanded steps (calibration).")
    parser.add_argument("--slot", type=int, required=True, choices=(1, 2, 3))
    parser.add_argument("--steps", type=int, required=True, help="commanded steps to issue (>= 1)")
    parser.add_argument("--yes-rotate", action="store_true", help="required: confirms a real motor will move")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)

    if get_hardware_mode() != "real":
        print("Refusing: SPD_HARDWARE_MODE must be 'real' (this tool drives a real motor).")
        return 2
    if not args.yes_rotate:
        print("Refusing: pass --yes-rotate to confirm that motor", args.slot, "may rotate.")
        return 2
    controller = MotorController.from_env()
    try:
        result = controller.calibration_rotate(args.slot, args.steps)
    finally:
        controller.cleanup()
    print(f"slot {args.slot}: commanded={result.commanded_steps} issued={result.executed_steps} "
          f"completed={result.completed} error={result.error}")
    print("Issued steps are COMMANDED steps; measure the real shaft rotation yourself. "
          "The slot is now position-unknown until recovery is confirmed.")
    return 0 if result.completed else 1


if __name__ == "__main__":
    sys.exit(main())
