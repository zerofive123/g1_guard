"""The environment a subprocess needs to speak DDS to the G1: the right NIC, and the vendored Unitree SDK.

The SDK is deliberately not installed in the project's environment. Only the subprocesses that talk to the robot
get it on PYTHONPATH, so the process serving the page can't import anything able to command motors."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import importlib.util
import os

from loguru import logger

from config.settings import use_utf8_output


class UnitreeSdkHelper:
    def __init__(self, sdk_dir: Path, interface: str) -> None:
        self.sdk_dir = sdk_dir
        self.interface = interface

    def environment(self) -> dict[str, str]:
        """Name the NIC explicitly: CycloneDDS left to choose picks the Wi-Fi next to a wired robot link, and then
        ping works while no DDS data ever arrives."""
        environment = dict(os.environ)
        if self.interface:
            environment["UNITREE_NIC"] = self.interface
        existing = environment.get("PYTHONPATH", "")
        environment["PYTHONPATH"] = f"{self.sdk_dir}{os.pathsep}{existing}" if existing else str(self.sdk_dir)
        return environment

    def problems(self) -> list[str]:
        """What is missing before a subprocess can talk DDS."""
        problems = [ ]
        if not self.sdk_dir.is_dir():
            problems.append(f"the vendored Unitree SDK is missing from {self.sdk_dir}")
        if importlib.util.find_spec("cyclonedds") is None:
            problems.append("the DDS transport isn't installed; run `uv sync --extra robot`")
        return problems


def demo_unitree_sdk_helper() -> None:
    from config.settings import GuardConfig, PathConfig

    helper = UnitreeSdkHelper(PathConfig.SDK_DIR, GuardConfig.DDS_INTERFACE)
    environment = helper.environment()
    logger.info("UNITREE_NIC={} PYTHONPATH starts with {}", environment["UNITREE_NIC"],
                environment["PYTHONPATH"].split(os.pathsep)[0])
    logger.info("Missing: {}", helper.problems() or "nothing")


def main() -> None:
    use_utf8_output()
    demo_unitree_sdk_helper()


if __name__ == "__main__":
    main()
