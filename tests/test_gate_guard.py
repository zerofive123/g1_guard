"""The gate guard's rules, against the simulated g1-concierge: nothing reaches a robot."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from component.gate_guard import GateBusy, GateEventQueue, GateGuard, GateSite
from component.robot_gesture import GestureService, arm_action_worker
from component.robot_gesture import service as gesture_module
from config.settings import GuardConfig
from util.concierge_simulator_helper import ConciergeSimulatorHelper

SITE = json.loads(GuardConfig.SITE_FILE.read_text(encoding="utf-8"))


def make_guard(walk_seconds: float = 0.2, site: dict | None = None, velocity_seconds: float = 0.0,
               clip_seconds: float = 0.05, hold_seconds: float = 0.1) -> tuple[GateGuard, ConciergeSimulatorHelper]:
    """The simulated map always holds the POIs of the real site file, whatever site the guard is given."""
    gate_site = GateSite(site or SITE)
    concierge = ConciergeSimulatorHelper([waypoint["poi"] for waypoint in SITE["waypoints"].values()],
                                         walk_seconds=walk_seconds, clip_seconds=clip_seconds,
                                         velocity_seconds=velocity_seconds)
    gestures = GestureService(gate_site.gestures, dry_run=True, settle_seconds=0.0)
    guard = GateGuard(gate_site, concierge, gestures, GateEventQueue(), poll_seconds=0.02, hold_seconds=hold_seconds)
    return guard, concierge


def assets_played(concierge: ConciergeSimulatorHelper) -> list[str]:
    assets = [call[1] for call in concierge.calls if call[0] == "start_speech"]
    return assets


class GateGuardTest(unittest.TestCase):
    def test_respond_notice_walk_then_warning_and_gesture(self) -> None:
        guard, concierge = make_guard(walk_seconds=0.6)
        result = guard.respond("gate_1")
        self.assertTrue(result["ok"])
        self.assertEqual((result["notice"]["kind"], result["warning"]["kind"]), ("departure", "warning"))
        self.assertEqual(result["gesture"]["gesture"], "refusal")
        # Held for gesture_seconds (hold_seconds here), then put down: the last arm action is the release.
        self.assertTrue(result["release"]["ok"])
        self.assertIsNone(guard.gestures.holding)
        self.assertEqual(guard.gestures.history[-1]["gesture"], "release")
        self.assertEqual(guard.status()["state"], "at_waypoint")
        speech = guard.wait_for_speech(5.0)
        self.assertEqual((speech["kind"], speech["played"]), ("warning", SITE["warning"]["languages"]))
        # The notice in every language as G1 sets off, the warning in every language once it has arrived.
        languages = SITE["warning"]["languages"]
        self.assertEqual(assets_played(concierge), [SITE["warning"]["departure_clips"][lang] for lang in languages]
                         + [SITE["warning"]["clips"][lang] for lang in languages])
        names = [call[0] for call in concierge.calls]
        # The velocity service before the goal.
        self.assertLess(names.index("start_velocity"), names.index("start_navigation"))
        first_warning = next(index for index, call in enumerate(concierge.calls)
                             if call == ("start_speech", SITE["warning"]["clips"][languages[0]]))
        self.assertLess(names.index("start_navigation"), first_warning)

    def test_arrival_cuts_a_notice_still_playing(self) -> None:
        guard, concierge = make_guard(walk_seconds=0.2, clip_seconds=2.0)
        result = guard.respond("gate_1")
        self.assertTrue(result["warning"]["started"])
        self.assertEqual(guard.status()["speech"]["kind"], "warning")
        names = [call[0] for call in concierge.calls]
        first_warning = next(index for index, call in enumerate(concierge.calls)
                             if call == ("start_speech", SITE["warning"]["clips"][SITE["warning"]["languages"][0]]))
        self.assertIn("stop_speech", names[:first_warning])
        guard.stop()
        self.assertEqual(guard.wait_for_speech(5.0)["state"], "cancelled")

    def test_a_stop_while_holding_keeps_the_arms_up(self) -> None:
        guard, _ = make_guard(hold_seconds=5.0)
        outcome = {}
        responder = threading.Thread(target=lambda: outcome.update(guard.respond("gate_1")))
        responder.start()
        deadline = time.monotonic() + 5.0
        while guard.gestures.holding != "refusal" and time.monotonic() < deadline:
            time.sleep(0.02)
        guard.stop()
        responder.join(2.0)
        self.assertFalse(responder.is_alive())
        self.assertIsNone(outcome["release"])
        self.assertEqual(guard.gestures.holding, "refusal")

    def test_return_puts_the_arms_down_first(self) -> None:
        guard, _ = make_guard()
        guard.go_to("gate_1")
        guard.gesture("refusal")
        result = guard.return_to_guard()
        self.assertTrue(result["ok"])
        self.assertIsNone(guard.gestures.holding)
        history = [entry["gesture"] for entry in guard.gestures.history]
        self.assertEqual(history[-1], "release")
        self.assertEqual(guard.status()["state"], "guarding")

    def test_one_walk_at_a_time_and_no_gesture_while_walking(self) -> None:
        guard, concierge = make_guard(walk_seconds=0.6)
        walker = threading.Thread(target=guard.go_to, args=("gate_1",))
        walker.start()
        time.sleep(0.1)
        with self.assertRaisesRegex(GateBusy, "already walking"):
            guard.go_to("gate_2")
        with self.assertRaisesRegex(GateBusy, "walking"):
            guard.gesture("refusal")
        # A response refused because G1 is walking starts no warning either.
        with self.assertRaisesRegex(GateBusy, "already walking"):
            guard.respond("gate_2")
        walker.join()
        self.assertEqual(guard.status()["state"], "at_waypoint")
        self.assertNotIn("start_speech", [call[0] for call in concierge.calls])

    def test_stop_mid_walk(self) -> None:
        guard, concierge = make_guard(walk_seconds=5.0)
        outcome = {}
        walker = threading.Thread(target=lambda: outcome.update(guard.go_to("gate_1")))
        walker.start()
        time.sleep(0.2)
        stopped = guard.stop()
        walker.join(5.0)
        self.assertTrue(stopped["stopped"])
        self.assertEqual(outcome["outcome"], "cancelled")
        self.assertEqual(guard.status()["state"], "stopped")
        self.assertIn(("stop_all",), concierge.calls)
        # The console stops the velocity service after a stop; the next walk starts it again.
        self.assertTrue(guard.return_to_guard()["ok"])
        self.assertEqual([call for call in concierge.calls if call[0] == "start_velocity"].__len__(), 2)

    def test_stop_before_setting_off(self) -> None:
        """A stop while the velocity service starts: no goal is sent, and G1 counts as stopped, not failed."""
        guard, concierge = make_guard(velocity_seconds=5.0)
        outcome = {}
        walker = threading.Thread(target=lambda: outcome.update(guard.go_to("gate_1")))
        walker.start()
        time.sleep(0.2)
        guard.stop()
        walker.join(5.0)
        self.assertEqual((outcome.get("ok"), outcome.get("outcome"), outcome.get("state")),
                         (False, "stopped", "stopped"))
        self.assertEqual(guard.status()["state"], "stopped")
        self.assertNotIn("start_navigation", [call[0] for call in concierge.calls])

    def test_unconfirmed_goal_ends_the_walk(self) -> None:
        """A goal g1-concierge ends as "unknown" ends the walk at once as an error, not after the 150 s timeout."""
        guard, concierge = make_guard(walk_seconds=5.0)
        outcome = {}
        walker = threading.Thread(target=lambda: outcome.update(guard.go_to("gate_1")))
        walker.start()
        time.sleep(0.2)
        with concierge.lock:
            concierge.goal.update(state="unknown", message="stop not confirmed")
        walker.join(2.0)
        self.assertFalse(walker.is_alive())
        self.assertEqual((outcome.get("ok"), outcome.get("outcome"), outcome.get("state")),
                         (False, "unknown", "error"))
        self.assertEqual(guard.status()["state"], "error")
        self.assertFalse(guard.status()["walking"])

    def test_refusals_leave_no_stale_state(self) -> None:
        guard, _ = make_guard()
        with self.assertRaisesRegex(ValueError, "Unknown waypoint"):
            guard.go_to("roof")
        broken = json.loads(json.dumps(SITE))
        broken["waypoints"]["gate_1"]["poi"] = "not on the map"
        guard, _ = make_guard(site=broken)
        with self.assertRaisesRegex(ValueError, "POI named"):
            guard.go_to("gate_1")
        self.assertEqual(guard.status()["state"], "error")
        self.assertFalse(guard.status()["walking"])
        with self.assertRaisesRegex(ValueError, "allowed gesture"):
            guard.gesture("turn_back_wave")
        with self.assertRaisesRegex(ValueError, "No warning clip"):
            guard.speak(["fr"])
        with self.assertRaisesRegex(ValueError, "gate waypoint"):
            guard.respond("guard")

    def test_second_warning_is_refused_while_the_first_plays(self) -> None:
        guard, _ = make_guard()
        guard.speak(["en", "zh"])
        with self.assertRaisesRegex(GateBusy, "Already speaking"):
            guard.speak()
        self.assertEqual(guard.wait_for_speech(5.0)["played"], ["en", "zh"])


class GateSiteAndEventsTest(unittest.TestCase):
    def test_site_is_cross_checked(self) -> None:
        broken = json.loads(json.dumps(SITE))
        broken["gates"]["3"] = "gate_3"
        broken["gestures"].append("moonwalk")
        broken["warning"]["clips"].pop("ta")
        broken["warning"]["clips"]["en"] = "denied_access_en"
        broken["warning"]["departure_clips"].pop("zh")
        broken["waypoints"]["gate_2"]["gesture_seconds"] = 0
        broken["waypoints"]["guard"]["gesture_seconds"] = 3
        with self.assertRaises(ValueError) as caught:
            GateSite(broken)
        message = str(caught.exception)
        for expected in ("gate 3 points at unknown waypoint", "moonwalk", "language ta has no clip",
                         "clip 'denied_access_en' (en) must be its file name", "language zh has no departure clip",
                         "waypoint gate_2: gesture_seconds", "waypoint guard: gesture_seconds"):
            self.assertIn(expected, message)
        # Departure clips are optional: without them G1 walks to the gate silently.
        quiet = json.loads(json.dumps(SITE))
        quiet["warning"].pop("departure_clips")
        self.assertEqual(GateSite(quiet).departure_clips, {})
        self.assertEqual(GateSite(SITE).waypoint_for_gate("1"), "gate_1")

    def test_events_once_in_order(self) -> None:
        queue = GateEventQueue()
        queue.add("denied_access", "1", "gate_1", event_id="a")
        queue.add("cleared", "1", "gate_1", event_id="b")
        self.assertEqual(queue.wait(0.1)["event_id"], "a")
        self.assertEqual(queue.wait(0.1)["type"], "cleared")
        self.assertIsNone(queue.wait(0.05))
        with self.assertRaisesRegex(ValueError, "already received"):
            queue.add("denied_access", "1", "gate_1", event_id="a")
        late = threading.Timer(0.1, lambda: queue.add("denied_access", "2", "gate_2"))
        late.start()
        self.assertEqual(queue.wait(2.0)["gate_id"], "2")


FAKE_WORKER = textwrap.dedent("""
    import json, sys
    print(json.dumps({"type": "ready"}), flush=True)
    for line in sys.stdin:
        message = json.loads(line)
        if message["command"] == "list":
            answer = {"request": message["request"], "ok": True, "code": 0, "data": "[22, 28, 29]"}
            print(json.dumps(answer), flush=True)
        else:
            code = 7404 if message["action_id"] == 28 else 0
            print(json.dumps({"request": message["request"], "ok": code == 0, "code": code, "data": None}), flush=True)
""")


# Says what the SDK says on stdout, then never answers: stuck in a DDS call.
SILENT_WORKER = textwrap.dedent("""
    import json, sys
    print("[ClientStub] send request error. id: 1", flush=True)
    print(json.dumps({"type": "ready"}), flush=True)
    for line in sys.stdin:
        pass
""")


class GestureWorkerTest(unittest.TestCase):
    """The live path's protocol, with stand-in workers: no SDK, no DDS, no robot."""

    def live_gestures(self, worker: str, **kwargs) -> GestureService:
        """A live GestureService whose worker is the given script."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        script = Path(folder.name) / "worker.py"
        script.write_text(worker, encoding="utf-8")
        for patcher in (mock.patch.object(gesture_module, "WORKER_SCRIPT", script),
                        mock.patch.object(gesture_module.UnitreeSdkHelper, "problems", return_value=[])):
            patcher.start()
            self.addCleanup(patcher.stop)
        gestures = GestureService(["refusal", "left_hand_win"], dry_run=False, settle_seconds=0.0,
                                  python_executable=sys.executable, **kwargs)
        self.addCleanup(gestures.close)
        return gestures

    def test_requests_answers_and_7404(self) -> None:
        gestures = self.live_gestures(FAKE_WORKER)
        self.assertEqual(gestures.robot_actions()["data"], "[22, 28, 29]")
        self.assertTrue(gestures.perform("refusal")["ok"])
        self.assertEqual(gestures.holding, "refusal")
        refused = gestures.perform("left_hand_win")
        self.assertFalse(refused["ok"])
        self.assertIn("7404", refused["error"])
        self.assertTrue(gestures.release()["ok"])
        self.assertIsNone(gestures.holding)

    def test_no_answer_ends_the_worker_and_counts_as_held(self) -> None:
        gestures = self.live_gestures(SILENT_WORKER, answer_seconds=0.3)
        started = time.monotonic()
        with self.assertRaisesRegex(TimeoutError, "in time"):
            gestures.perform("refusal")
        self.assertLess(time.monotonic() - started, 5.0)
        # G1 may have crossed its arms anyway: the next walk must put them down first.
        self.assertEqual(gestures.holding, "refusal")
        self.assertFalse(gestures.status()["worker_running"])
        # The next request starts a fresh worker, and fails the same way rather than hanging.
        with self.assertRaises(TimeoutError):
            gestures.release()
        self.assertEqual(gestures.holding, "refusal")

    def test_the_worker_answers_every_request_even_when_the_sdk_raises(self) -> None:
        client = mock.Mock()
        client.ExecuteAction.side_effect = RuntimeError("DDS write failed")
        client.GetActionList.return_value = (0, "[22]")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            arm_action_worker.serve(client, ['{"request": 1, "command": "execute", "action_id": 22}\n', "not json\n",
                                             '{"request": 2, "command": "list"}\n'])
        answers = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([answer["request"] for answer in answers], [1, None, 2])
        self.assertIn("DDS write failed", answers[0]["error"])
        self.assertTrue(answers[2]["ok"])


if __name__ == "__main__":
    unittest.main()
