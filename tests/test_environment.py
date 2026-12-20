"""The environment contract: the MCP server can't import the robot SDK; the gesture subprocess can."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import unittest

from config.settings import GuardConfig, PathConfig
from util.unitree_sdk_helper import UnitreeSdkHelper


class EnvironmentTest(unittest.TestCase):
    def test_the_sdk_is_absent_from_the_server_environment(self) -> None:
        self.assertIsNone(importlib.util.find_spec("unitree_sdk2py"))
        self.assertTrue((PathConfig.SDK_DIR / "unitree_sdk2py" / "g1" / "arm").is_dir())

    def test_the_server_stays_light(self) -> None:
        """It runs on G1's PC2 beside g1-concierge: nothing heavy may creep into the entry point."""
        completed = subprocess.run([sys.executable, "-c", "import sys, app.guard_main; heavy = [m for m in "
                                    "('mujoco', 'pinocchio', 'pink', 'viser', 'cv2', 'numpy', 'unitree_sdk2py') "
                                    "if m in sys.modules]; print(heavy)"],
                                   capture_output=True, text=True, timeout=120, cwd=PathConfig.BASE_DIR)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "[]")

    @unittest.skipIf(importlib.util.find_spec("cyclonedds") is None, "robot extra not installed: uv sync --extra robot")
    def test_the_gesture_subprocess_reaches_the_sdk(self) -> None:
        environment = UnitreeSdkHelper(PathConfig.SDK_DIR, GuardConfig.DDS_INTERFACE).environment()
        probe = ("import cyclonedds; from unitree_sdk2py.g1.arm.g1_arm_action_client import G1ArmActionClient, "
                 "action_map; print(action_map['reject'])")
        completed = subprocess.run([sys.executable, "-c", probe],
                                   capture_output=True, text=True, env=environment, timeout=120)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "22")


if __name__ == "__main__":
    unittest.main()
