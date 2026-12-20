"""The gate guard: G1 stands watch at its guard point, goes to a fixed waypoint in front of a gate when someone is
refused there (saying "please wait" as it sets off), warns them there in the site's languages while it gestures, and
goes back when the gate clears.

The chat model decides when; this decides what is allowed, so a confused model can't do anything unsafe:

* G1 only ever walks to waypoints from the site file, never to coordinates.
* One walk at a time. The arms are put down before every walk, and gestures wait until G1 has arrived.
* Speech plays in the background, clip after clip, so G1 can speak while it walks or gestures.
* stop() works at any time, also while a walk is in progress: it is the console's Stop robot.

Walking and speech go through g1-concierge (ConciergeClientHelper, or its simulator in dry run); gestures are G1's
built-in arm actions (GestureService)."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import threading
import time
import uuid

from loguru import logger

from component.gate_guard.events import GateEventQueue
from component.gate_guard.site import GateSite
from component.robot_gesture.service import GestureService
from config.settings import ConciergeConfig, use_utf8_output
from util.concierge_client_helper import ConciergeError

# How a goal ends (execution.state in g1-concierge's status). "unknown": the goal broke off unexpectedly, or its stop
# wasn't confirmed; G1 should be checked.
GOAL_ENDINGS = ("succeeded", "failed", "cancelled", "unknown")


class GateBusy(RuntimeError):
    """Refused because something else is in progress; the API answers it with 409."""


class GateGuard:
    """States: idle (where G1 is isn't known yet), moving, at_waypoint, guarding (at the guard point), stopped,
    error."""

    def __init__(self, site: GateSite, concierge, gestures: GestureService, events: GateEventQueue, **kwargs) -> None:
        """concierge: ConciergeClientHelper or ConciergeSimulatorHelper. kwargs: mode (for status), poll_seconds,
        hold_seconds (replaces every waypoint's gesture_seconds; for tests and demos)."""
        self.site = site
        self.concierge = concierge
        self.gestures = gestures
        self.events = events
        self.mode = kwargs.get("mode", "dry_run")
        self.poll_seconds = float(kwargs.get("poll_seconds", ConciergeConfig.POLL_SECONDS))
        self.hold_seconds = kwargs.get("hold_seconds")
        self.lock = threading.Lock()
        # Held for the whole of a walk; a second walk is refused rather than queued.
        self.walking = threading.Lock()
        self.stop_requested = threading.Event()
        self.state = "idle"
        self.waypoint: str | None = None
        self.target: str | None = None
        self.message = "Where G1 stands isn't known yet; return_to_guard puts it on its guard point."
        self.speech = {"state": "idle", "kind": None, "languages": [], "playing": None, "played": [], "error": ""}
        self.speech_cancel = threading.Event()
        self.speech_thread: threading.Thread | None = None

    # ---- reading -------------------------------------------------------------------------------------------------
    def status(self) -> dict:
        with self.lock:
            view = {"mode": self.mode, "state": self.state, "waypoint": self.waypoint, "target": self.target,
                    "walking": self.walking.locked(), "message": self.message, "speech": dict(self.speech)}
        view["gestures"] = self.gestures.status()
        view["events"] = self.events.snapshot()
        view["robot"] = self._robot()
        return view

    def waypoints(self) -> list[dict]:
        listing = self.site.listing()
        return listing

    # ---- walking -------------------------------------------------------------------------------------------------
    def go_to(self, name: str) -> dict:
        """Walk to one waypoint and wait until G1 arrives, fails or is stopped. G1 WALKS."""
        if name not in self.site.waypoints:
            raise ValueError(f"Unknown waypoint {name}; use one of {sorted(self.site.waypoints)}")
        if not self.walking.acquire(blocking=False):
            raise GateBusy(f"G1 is already walking to {self.target}; wait for it, or stop_robot")
        try:
            self.stop_requested.clear()
            self._set(state="moving", waypoint=None, target=name, message=f"Walking to {name}")
            if self.gestures.holding:
                self.gestures.release()
            point, map_id, session_id = self._point(name)
            self._ensure_velocity()
            if self.stop_requested.is_set():
                # Stopped before G1 set off: no goal is sent.
                outcome = "stopped"
            else:
                goal_id = uuid.uuid4().hex
                self.concierge.start_navigation(goal_id, map_id, session_id, point)
                outcome = self._wait_for_goal(goal_id)
            arrived = outcome == "succeeded"
            if arrived:
                state = "guarding" if name == self.site.guard_waypoint else "at_waypoint"
                self._set(state=state, waypoint=name, target=None, message=f"At {name}")
            else:
                state = "stopped" if self.stop_requested.is_set() else "error"
                self._set(state=state, waypoint=None, target=None, message=f"Didn't reach {name}: {outcome}")
            result = {"ok": arrived, "waypoint": name, "outcome": outcome, "state": state}
        except Exception as error:
            # Whatever went wrong, G1 is no longer "moving" as far as anyone asking should be told; after a stop,
            # what failed is part of stopping (the console refuses a goal once its velocity service is stopped).
            state = "stopped" if self.stop_requested.is_set() else "error"
            self._set(state=state, target=None, message=str(error))
            raise
        finally:
            self.walking.release()
        logger.info("Walk to {}: {}", name, result)
        return result

    def return_to_guard(self) -> dict:
        """Arms down, then back to the guard point."""
        result = self.go_to(self.site.guard_waypoint)
        return result

    # ---- speaking ------------------------------------------------------------------------------------------------
    def speak(self, languages: list[str] | None = None) -> dict:
        """Start the warning in the given languages (default all, in the site's order); returns at once."""
        languages = list(languages or self.site.languages)
        unknown = [language for language in languages if language not in self.site.languages]
        if unknown:
            raise ValueError(f"No warning clip for {unknown}; languages: {self.site.languages}")
        result = self._start_speech("warning", languages, self.site.clips)
        return result

    def _start_speech(self, kind: str, languages: list[str], clips: dict[str, str]) -> dict:
        """One round of clips (kind: departure or warning), language after language, in the background; refused while
        another round plays. Returns at once."""
        with self.lock:
            if self.speech_thread is not None and self.speech_thread.is_alive():
                raise GateBusy(f"Already speaking ({self.speech['playing']}); it ends by itself or with stop_robot")
            self.speech = {"state": "speaking", "kind": kind, "languages": languages, "playing": None, "played": [],
                           "error": ""}
            self.speech_cancel = threading.Event()
            self.speech_thread = threading.Thread(target=self._play, args=(languages, clips, self.speech_cancel),
                                                  daemon=True, name=f"gate-{kind}")
            self.speech_thread.start()
        result = {"started": True, "kind": kind, "languages": languages, "clips": [clips[lang] for lang in languages]}
        return result

    def _cut_speech(self) -> None:
        """Stop the round being played, if any, and wait for it to end, so the next round can start at once."""
        with self.lock:
            thread, cancel = self.speech_thread, self.speech_cancel
        if thread is not None and thread.is_alive():
            cancel.set()
            thread.join(ConciergeConfig.SPEECH_STOP_TIMEOUT_SECONDS)

    def wait_for_speech(self, timeout: float) -> dict:
        """For callers that must not move on before the warning ends (tests, demos)."""
        thread = self.speech_thread
        if thread is not None:
            thread.join(timeout)
        with self.lock:
            speech = dict(self.speech)
        return speech

    # ---- gestures ------------------------------------------------------------------------------------------------
    def gesture(self, name: str) -> dict:
        """One of G1's built-in gestures; refused while G1 walks."""
        if self.walking.locked():
            raise GateBusy("G1 is walking; gestures wait until it has arrived")
        execution = self._robot().get("execution") or {}
        if execution.get("active"):
            raise GateBusy("g1-concierge reports a goal in progress; gestures wait until G1 stands still")
        result = self.gestures.perform(name)
        return result

    def release_arms(self) -> dict:
        result = self.gestures.release()
        return result

    # ---- the whole response --------------------------------------------------------------------------------------
    def respond(self, waypoint: str) -> dict:
        """Someone was refused at the gate in front of waypoint. Say "please wait" as G1 sets off (when the site has
        departure clips) and go there; then start the warning and make the waypoint's gesture together, hold it
        gesture_seconds and put the arms down (no gesture_seconds: held until G1 walks again). Returns then; the
        warning may still be playing."""
        if waypoint not in self.site.waypoints or waypoint == self.site.guard_waypoint:
            gates = [name for name in self.site.waypoints if name != self.site.guard_waypoint]
            raise ValueError(f"Respond at a gate waypoint: {gates}")
        # Checked before anything is said, so a refused response leaves nothing playing.
        if self.walking.locked():
            raise GateBusy(f"G1 is already walking to {self.target}; wait for it, or stop_robot")
        notice = None
        if self.site.departure_clips:
            try:
                notice = self._start_speech("departure", self.site.languages, self.site.departure_clips)
            except GateBusy as busy:
                notice = {"started": False, "reason": str(busy)}
        walk = self.go_to(waypoint)
        warning = gesture = release = None
        if walk["ok"]:
            # At the gate the warning matters most: whatever still plays (the notice) is cut short.
            self._cut_speech()
            try:
                warning = self.speak()
            except GateBusy as busy:
                warning = {"started": False, "reason": str(busy)}
            name = self.site.waypoints[waypoint].get("gesture")
            if name:
                gesture = self.gesture(name)
                release = self._hold_then_release(waypoint, name) if gesture["ok"] else None
        result = {"ok": walk["ok"] and (gesture is None or gesture["ok"]) and (release is None or release["ok"]),
                  "notice": notice, "walk": walk, "warning": warning, "gesture": gesture, "release": release}
        return result

    def _hold_then_release(self, waypoint: str, name: str) -> dict | None:
        """Hold the gesture for the waypoint's gesture_seconds, then put the arms down. None when it is held on: no
        gesture_seconds, a stop (stopping never adds a movement), or G1 already set off or moved on to another gesture.
        """
        seconds = self.site.waypoints[waypoint].get("gesture_seconds")
        if seconds is None:
            return None
        seconds = float(self.hold_seconds if self.hold_seconds is not None else seconds)
        # Event.wait returns True as soon as stop() sets the event, so a stop ends the hold at once.
        if self.stop_requested.wait(seconds):
            return None
        if self.walking.locked() or self.gestures.holding != name:
            return None
        release = self.gestures.release()
        return release

    # ---- stopping ------------------------------------------------------------------------------------------------
    def stop(self) -> dict:
        """Stop walking and speaking now (the console's Stop robot). G1 keeps standing; held arms stay up until
        release_arms, so stopping never adds a movement."""
        self.stop_requested.set()
        self.speech_cancel.set()
        try:
            self.concierge.stop_all()
            outcome = "stopped"
        except ConciergeError as error:
            outcome = f"Stop robot failed: {error}. Use the remote control."
            logger.error("{}", outcome)
        self._set(state="stopped", target=None, message=outcome)
        result = {"stopped": outcome == "stopped", "message": outcome, "holding": self.gestures.holding}
        return result

    def close(self) -> None:
        self.speech_cancel.set()
        self.gestures.close()
        self.concierge.close()

    # ---- internals -----------------------------------------------------------------------------------------------
    def _set(self, **changes) -> None:
        with self.lock:
            for key, value in changes.items():
                setattr(self, key, value)

    def _robot(self) -> dict:
        try:
            snapshot = self.concierge.status()
        except ConciergeError as error:
            return {"reachable": False, "error": str(error)}
        navigation = snapshot.get("navigation", {})
        robot = {"reachable": True, "localized": bool(navigation.get("ready")), "pose": navigation.get("pose"),
                 "execution": navigation.get("execution"), "tour_active": bool(snapshot.get("task", {}).get("active"))}
        return robot

    def _point(self, name: str) -> tuple[dict, str, str]:
        listing = self.concierge.pois()
        if not listing.get("ready"):
            raise RuntimeError("G1 isn't localized on a map; localize it on g1-concierge first")
        poi = self.site.waypoints[name]["poi"]
        matches = [point for point in listing.get("points", []) if point.get("name") == poi]
        if len(matches) != 1:
            raise ValueError(f"Waypoint {name} needs exactly one POI named {poi!r} on the current map; found "
                             f"{len(matches)}. Create it on g1-concierge's POI page.")
        point = {axis: float(matches[0][axis]) for axis in ("x", "y", "yaw")}
        located = (point, listing["map_id"], listing["session_id"])
        return located

    def _ensure_velocity(self) -> None:
        """The velocity service must run before a goal; the console stops it after a cancel or a failure. Returns at
        once, starting nothing, when a stop is requested; go_to then sends no goal."""
        deadline = time.monotonic() + ConciergeConfig.VELOCITY_START_TIMEOUT_SECONDS
        started = False
        while time.monotonic() < deadline:
            if self.stop_requested.is_set():
                return
            snapshot = self.concierge.status()
            if snapshot.get("task", {}).get("active"):
                raise GateBusy("A g1-concierge tour is running; stop it before the gate guard moves G1")
            state = snapshot["navigation"]["execution"]["velocity_state"]
            if state == "running":
                return
            if state == "unknown":
                raise RuntimeError("g1-concierge couldn't confirm the velocity service stopped; check G1 first")
            if state == "stopped" and not started:
                self.concierge.start_velocity()
                started = True
            time.sleep(self.poll_seconds)
        raise TimeoutError("The velocity service didn't start in time")

    def _wait_for_goal(self, goal_id: str) -> str:
        deadline = time.monotonic() + ConciergeConfig.NAVIGATION_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            execution = self.concierge.status()["navigation"]["execution"]
            if execution.get("goal_id") == goal_id and execution.get("state") in GOAL_ENDINGS:
                # Not arrived: g1-concierge's own reason goes to the log.
                if execution["state"] != "succeeded":
                    logger.warning("Goal {} ended {}: {}", goal_id, execution["state"], execution.get("message", ""))
                return execution["state"]
            time.sleep(self.poll_seconds)
        self.concierge.cancel_navigation(goal_id)
        return "timeout"

    def _play(self, languages: list[str], clips: dict[str, str], cancel: threading.Event) -> None:
        """One clip after another (clips: language -> clip); the console plays one at a time."""
        try:
            for language in languages:
                if cancel.is_set():
                    break
                with self.lock:
                    self.speech["playing"] = language
                job_id = uuid.uuid4().hex
                self.concierge.start_speech(job_id, clips[language])
                deadline = time.monotonic() + ConciergeConfig.SPEECH_TIMEOUT_SECONDS
                while time.monotonic() < deadline and not cancel.is_set():
                    status = self.concierge.speech_status()
                    if status.get("job_id") == job_id and not status.get("active"):
                        break
                    time.sleep(self.poll_seconds)
                if cancel.is_set():
                    self.concierge.stop_speech(job_id)
                    break
                with self.lock:
                    self.speech["played"].append(language)
            with self.lock:
                self.speech.update(state="cancelled" if cancel.is_set() else "done", playing=None)
        except ConciergeError as error:
            logger.error("Warning stopped: {}", error)
            with self.lock:
                self.speech.update(state="failed", playing=None, error=str(error))


def demo_gate_guard() -> None:
    """Dry run against the simulated console: a refusal at gate 1, then back to the guard point."""
    from util.concierge_simulator_helper import ConciergeSimulatorHelper

    site = GateSite.load()
    concierge = ConciergeSimulatorHelper([waypoint["poi"] for waypoint in site.waypoints.values()],
                                         walk_seconds=0.5, clip_seconds=0.2)
    guard = GateGuard(site, concierge, GestureService(site.gestures, dry_run=True, settle_seconds=0.0),
                      GateEventQueue(), poll_seconds=0.05, hold_seconds=0.3)
    logger.info("Back to guard: {}", guard.return_to_guard())
    gate = next(iter(site.gates))
    logger.info("Respond at gate {}: {}", gate, guard.respond(site.waypoint_for_gate(gate)))
    logger.info("Speech: {}", guard.wait_for_speech(5.0))
    logger.info("Return: {}", guard.return_to_guard())
    logger.info("Console was asked: {}", [call[0] for call in concierge.calls])


def main() -> None:
    use_utf8_output()
    demo_gate_guard()


if __name__ == "__main__":
    main()
