"""A stand-in for g1-concierge with the same methods as ConciergeClientHelper, for dry runs and tests.

Nothing reaches a robot. It holds one localized map with the given points, a velocity service that starts after
velocity_seconds (at once by default),
goals that arrive after walk_seconds, clips that play for clip_seconds, and a Stop robot that cancels the goal.
The answers have the shapes the real console gives, and it refuses what the real one refuses (a second goal, a goal
without the velocity service, a second clip), so whatever drives it is exercised the same way."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import math
import threading
import time

from loguru import logger

from config.settings import GuardConfig, use_utf8_output
from util.concierge_client_helper import ConciergeError


class ConciergeSimulatorHelper:
    MAP_ID = "map-dry-run"
    SESSION_ID = "session-dry-run"

    def __init__(self, point_names: list[str], **kwargs) -> None:
        """kwargs: walk_seconds, clip_seconds, velocity_seconds (how long the velocity service takes to start; the
        real one runs its own checks first)."""
        self.walk_seconds = float(kwargs.get("walk_seconds", GuardConfig.DRY_RUN_WALK_SECONDS))
        self.clip_seconds = float(kwargs.get("clip_seconds", GuardConfig.DRY_RUN_CLIP_SECONDS))
        self.velocity_seconds = float(kwargs.get("velocity_seconds", 0.0))
        self.velocity_started = 0.0
        self.lock = threading.Lock()
        # Points on a circle, so every walk has a distance and a heading.
        self.points = [{"id": f"poi-{index}", "name": name, "x": round(2.0 * math.cos(index), 3),
                        "y": round(2.0 * math.sin(index), 3), "yaw": 0.0} for index, name in enumerate(point_names)]
        self.pose = {"x": 0.0, "y": 0.0, "yaw": 0.0}
        self.velocity_state = "stopped"
        self.goal = None
        self.speech = {"state": "idle", "active": False, "job_id": None, "asset": None, "kind": None, "message": ""}
        # What was asked of it, in order, for tests and the dry-run log.
        self.calls: list[tuple] = []

    def status(self) -> dict:
        with self.lock:
            self._advance()
            goal = self.goal or {}
            execution = {"state": goal.get("state", "idle"), "active": goal.get("state") == "navigating",
                         "goal_id": goal.get("goal_id"), "target": goal.get("target"),
                         "message": goal.get("message", ""),
                         "velocity_state": self.velocity_state, "cleanup_required": False}
            snapshot = {"navigation": {"map_id": self.MAP_ID, "session_id": self.SESSION_ID, "ready": True,
                                       "pose": dict(self.pose), "execution": execution},
                        "task": {"active": False, "state": "idle"},
                        "system": {"ros_status": "navigation_services_ready"}}
        return snapshot

    def pois(self) -> dict:
        listing = {"map_id": self.MAP_ID, "map_name": "dry run", "session_id": self.SESSION_ID, "ready": True,
                   "pose": dict(self.pose), "points": [dict(point) for point in self.points]}
        return listing

    def start_velocity(self) -> dict:
        with self.lock:
            self.calls.append(("start_velocity",))
            self.velocity_state = "starting"
            self.velocity_started = time.monotonic()
            self._advance()
            answer = {"velocity_state": self.velocity_state}
        return answer

    def start_navigation(self, goal_id: str, map_id: str, session_id: str, target: dict) -> dict:
        with self.lock:
            self._advance()
            self.calls.append(("start_navigation", dict(target)))
            if (map_id, session_id) != (self.MAP_ID, self.SESSION_ID):
                raise ConciergeError(409, "定位或地图已变化，请重新选点")
            if self.velocity_state != "running":
                raise ConciergeError(409, "请先点击“启动速度服务”，等待服务就绪后再导航")
            if self.goal and self.goal["state"] == "navigating":
                raise ConciergeError(409, "已有导航或清理尚未完成")
            self.goal = {"goal_id": goal_id, "target": dict(target), "state": "navigating", "started": time.monotonic(),
                         "message": "navigating"}
        return {"state": "starting", "goal_id": goal_id}

    def cancel_navigation(self, goal_id: str) -> dict:
        with self.lock:
            self.calls.append(("cancel_navigation", goal_id))
            if self.goal and self.goal["goal_id"] == goal_id and self.goal["state"] == "navigating":
                self.goal.update(state="cancelled", message="cancelled")
            # The real console stops the velocity service after a cancel.
            self.velocity_state = "stopped"
        return {"state": "cancelling"}

    def stop_all(self) -> dict:
        with self.lock:
            self.calls.append(("stop_all",))
            if self.goal and self.goal["state"] == "navigating":
                self.goal.update(state="cancelled", message="Stop robot")
            self.velocity_state = "stopped"
            if self.speech["active"]:
                self.speech.update(state="cancelled", active=False)
        return {"stopped": True}

    def start_speech(self, job_id: str, asset: str) -> dict:
        with self.lock:
            self._advance()
            self.calls.append(("start_speech", asset))
            if self.speech["active"]:
                raise ConciergeError(409, "已有试听正在进行，请先停止")
            self.speech = {"state": "playing", "active": True, "job_id": job_id, "asset": asset, "kind": "speech",
                           "message": f"playing {asset}", "started": time.monotonic()}
        return {key: value for key, value in self.speech.items() if key != "started"}

    def speech_status(self) -> dict:
        with self.lock:
            self._advance()
            status = {key: value for key, value in self.speech.items() if key != "started"}
        return status

    def stop_speech(self, job_id: str) -> dict:
        with self.lock:
            self.calls.append(("stop_speech", job_id))
            if self.speech.get("job_id") == job_id and self.speech["active"]:
                self.speech.update(state="cancelled", active=False)
        return self.speech_status()

    def close(self) -> None:
        pass

    def _advance(self) -> None:
        """Caller holds the lock: finish what has run long enough."""
        now = time.monotonic()
        if self.velocity_state == "starting" and now - self.velocity_started >= self.velocity_seconds:
            self.velocity_state = "running"
        if self.goal and self.goal["state"] == "navigating" and now - self.goal["started"] >= self.walk_seconds:
            self.goal.update(state="succeeded", message="reached")
            self.pose = dict(self.goal["target"])
        if self.speech["active"] and now - self.speech["started"] >= self.clip_seconds:
            self.speech.update(state="completed", active=False)


def demo_concierge_simulator_helper() -> None:
    simulator = ConciergeSimulatorHelper(["guard", "gate_1"], walk_seconds=0.3, clip_seconds=0.2)
    point = simulator.pois()["points"][1]
    simulator.start_velocity()
    simulator.start_navigation("a" * 32, simulator.MAP_ID, simulator.SESSION_ID, point)
    time.sleep(0.4)
    logger.info("After the walk: {}", simulator.status()["navigation"]["execution"]["state"])
    simulator.start_speech("b" * 32, "denied_access_en.wav")
    logger.info("Speech: {}", simulator.speech_status()["state"])


def main() -> None:
    use_utf8_output()
    demo_concierge_simulator_helper()


if __name__ == "__main__":
    main()
