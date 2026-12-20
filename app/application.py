"""Build the gate guard's capabilities once per process: the site file, the gate event queue, and GateGuard with its
way to g1-concierge (the real one, or its simulator in dry run) and to G1's built-in arm gestures."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from dataclasses import dataclass

from loguru import logger

from component.gate_guard import GateEventQueue, GateGuard, GateSite
from component.robot_gesture import GestureService
from config.settings import ConciergeConfig, GuardConfig, use_utf8_output
from util.concierge_client_helper import ConciergeClientHelper
from util.concierge_simulator_helper import ConciergeSimulatorHelper


@dataclass
class GuardApplication:
    mode: str
    site: GateSite
    events: GateEventQueue
    guard: GateGuard

    @classmethod
    def build(cls, mode: str = GuardConfig.MODE, site_path: Path = GuardConfig.SITE_FILE, **kwargs) -> GuardApplication:
        """mode: "dry_run" (simulated console, gestures only logged) or "live". kwargs: concierge (a stand-in, for
        tests), walk_seconds and clip_seconds (dry run), poll_seconds, settle_seconds, hold_seconds (replaces every
        waypoint's gesture_seconds; tests and demos)."""
        if mode not in ("dry_run", "live"):
            raise ValueError(f"GuardConfig.MODE must be dry_run or live, not {mode}")
        site = GateSite.load(site_path)
        if "concierge" in kwargs:
            concierge = kwargs["concierge"]
        elif mode == "live":
            concierge = ConciergeClientHelper(ConciergeConfig.BASE_URL)
        else:
            concierge = ConciergeSimulatorHelper([waypoint["poi"] for waypoint in site.waypoints.values()],
                                                 **{key: kwargs[key] for key in ("walk_seconds", "clip_seconds")
                                                    if key in kwargs})
        settle = {"settle_seconds": kwargs["settle_seconds"]} if "settle_seconds" in kwargs else {}
        gestures = GestureService(site.gestures, dry_run=mode != "live", **settle)
        events = GateEventQueue()
        guard = GateGuard(site, concierge, gestures, events, mode=mode,
                          **{key: kwargs[key] for key in ("poll_seconds", "hold_seconds") if key in kwargs})
        application = cls(mode=mode, site=site, events=events, guard=guard)
        return application

    def close(self) -> None:
        self.guard.close()


def demo_application() -> None:
    application = GuardApplication.build("dry_run", walk_seconds=0.3, clip_seconds=0.1, poll_seconds=0.05,
                                        settle_seconds=0.0, hold_seconds=0.3)
    logger.info("Mode {}, waypoints {}", application.mode, [entry["name"] for entry in application.guard.waypoints()])
    logger.info("Status: {}", application.guard.status()["state"])
    application.close()


def main() -> None:
    use_utf8_output()
    demo_application()


if __name__ == "__main__":
    main()
