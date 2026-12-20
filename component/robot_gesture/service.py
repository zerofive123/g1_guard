"""G1's built-in arm gestures (refusal, left/right hand win…), by name, through its own motion controller.

Only gestures named in the site file can be run, and they map to G1's preset action IDs (G1ArmActionConfig). Some
presets hold their pose (refusal holds both arms crossed) until a release (ID 99) puts the arms back, so the service
remembers what it may be holding, and release() is safe to call at any time: with nothing held it moves nothing.

Preconditions belong to whoever calls: G1 must be standing in main motion control (G1 answers 7404 otherwise), and
not walking. In dry run nothing is sent; the requests are only logged."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import contextlib
import json
import queue
import subprocess
import threading
import time

from loguru import logger

from config.settings import G1ArmActionConfig, GuardConfig, PathConfig, use_utf8_output
from util.unitree_sdk_helper import UnitreeSdkHelper

WORKER_SCRIPT = Path(__file__).resolve().parent / "arm_action_worker.py"


class GestureService:
    def __init__(self, allowed: list[str], dry_run: bool = True, **kwargs) -> None:
        """allowed: gesture names the site permits. kwargs: interface, python_executable, settle_seconds,
        answer_seconds (how long to wait for the worker's answer)."""
        unknown = [name for name in allowed if name not in G1ArmActionConfig.ACTIONS]
        if unknown:
            raise ValueError(f"Unknown G1 gestures {unknown}; known: {sorted(G1ArmActionConfig.ACTIONS)}")
        self.allowed = list(allowed)
        self.dry_run = dry_run
        self.interface = kwargs.get("interface", GuardConfig.DDS_INTERFACE)
        self.python_executable = kwargs.get("python_executable", sys.executable)
        self.settle_seconds = float(kwargs.get("settle_seconds", G1ArmActionConfig.RELEASE_SETTLE_SECONDS))
        self.answer_seconds = float(kwargs.get("answer_seconds", G1ArmActionConfig.ANSWER_TIMEOUT_SECONDS))
        self.sdk = UnitreeSdkHelper(PathConfig.SDK_DIR, self.interface)
        self.lock = threading.Lock()
        self.process: subprocess.Popen | None = None
        # The worker's output lines, read by a thread so an answer can be waited for with a timeout; None at its end.
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.request = 0
        # The last gesture performed and not released yet; G1 may still be holding it.
        self.holding: str | None = None
        self.history: list[dict] = []

    def perform(self, name: str) -> dict:
        """Run one allowed gesture; a gesture still held is released first."""
        if name not in self.allowed:
            raise ValueError(f"{name} isn't an allowed gesture; use one of {self.allowed}")
        with self.lock:
            if self.holding and self.holding != name:
                self._send(G1ArmActionConfig.RELEASE_ID, "release")
                time.sleep(self.settle_seconds)
            asked = self.request
            try:
                result = self._send(G1ArmActionConfig.ACTIONS[name], name)
            except (RuntimeError, TimeoutError):
                if self.request != asked:
                    # Asked, never answered: G1 may be running it, so the next walk puts the arms down first.
                    self.holding = name
                raise
            self.holding = name if result["ok"] else self.holding
        return result

    def release(self) -> dict:
        """Put the arms back. Waits for them to come down when something may have been held."""
        with self.lock:
            was_holding = self.holding
            result = self._send(G1ArmActionConfig.RELEASE_ID, "release")
            if result["ok"]:
                self.holding = None
                if was_holding:
                    time.sleep(self.settle_seconds)
        return result

    def robot_actions(self) -> dict:
        """What G1's firmware says it can do (GetActionList); in dry run, the configured table."""
        if self.dry_run:
            return {"ok": True, "code": 0, "data": G1ArmActionConfig.ACTIONS, "dry_run": True}
        with self.lock:
            answer = self._ask({"command": "list"})
        return answer

    def status(self) -> dict:
        view = {"dry_run": self.dry_run, "allowed": self.allowed, "holding": self.holding,
                "worker_running": self.process is not None and self.process.poll() is None,
                "last": self.history[-1] if self.history else None}
        return view

    def close(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.process is not None:
            # Close our end of the worker's stdin; the reader thread closes its stdout once the output ends.
            with contextlib.suppress(OSError):
                self.process.stdin.close()
        self.process = None

    def _send(self, action_id: int, name: str) -> dict:
        """Caller holds the lock."""
        if self.dry_run:
            result = {"ok": True, "code": 0, "gesture": name, "action_id": action_id, "dry_run": True}
            logger.info("Dry run: G1 arm action {} ({})", name, action_id)
        else:
            answer = self._ask({"command": "execute", "action_id": action_id})
            result = {"ok": answer["ok"], "code": answer["code"], "gesture": name, "action_id": action_id}
            if answer.get("error"):
                result["error"] = answer["error"]
            elif answer["code"] == 7404:
                result["error"] = "G1 refused (7404): it must be standing in main motion control, not damped"
            logger.info("G1 arm action {} ({}) -> code {}", name, action_id, answer["code"])
        self.history = (self.history + [{**result, "at": time.time()}])[-20:]
        return result

    def _ask(self, message: dict) -> dict:
        """Caller holds the lock. Starts the worker on first use; one request, one answer."""
        self._ensure_worker()
        self.request += 1
        try:
            self.process.stdin.write(json.dumps({**message, "request": self.request}) + "\n")
            self.process.stdin.flush()
        except OSError as error:
            self.close()
            raise RuntimeError("The arm action worker stopped; see the service log") from error
        deadline = time.monotonic() + self.answer_seconds
        while True:
            answer = self._next_answer(deadline)
            if answer is None:
                # It may be stuck in a DDS call: end it, and the next request starts a fresh one.
                self.close()
                raise TimeoutError("G1 didn't answer the arm action request in time")
            if answer.get("request") == self.request:
                return answer

    def _next_answer(self, deadline: float) -> dict | None:
        """Caller holds the lock. The worker's next JSON object, or None when none came by deadline. Other lines (the
        SDK prints its errors to stdout, Python its tracebacks to stderr) go to the log."""
        while True:
            try:
                line = self.lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                return None
            if line is None:
                self.close()
                raise RuntimeError("The arm action worker stopped; see the service log")
            try:
                answer = json.loads(line)
            except ValueError:
                answer = None
            if isinstance(answer, dict):
                return answer
            logger.warning("Arm action worker: {}", line.rstrip())

    @staticmethod
    def _read_lines(stream, lines: queue.Queue) -> None:
        """One thread per worker, with that worker's own queue, so a late line never reaches the next worker."""
        try:
            for line in iter(stream.readline, ""):
                lines.put(line)
        except (OSError, ValueError):
            pass
        # The output has ended (the worker exited): close the pipe, then put None to mark the end.
        with contextlib.suppress(OSError, ValueError):
            stream.close()
        lines.put(None)

    def _ensure_worker(self) -> None:
        if self.process is not None and self.process.poll() is None:
            return
        problems = self.sdk.problems()
        if problems:
            raise RuntimeError("Can't reach G1's arm actions: " + "; ".join(problems))
        command = [self.python_executable, str(WORKER_SCRIPT), "--interface", self.interface,
                   "--domain", str(GuardConfig.DDS_DOMAIN_ID),
                   "--timeout", f"{G1ArmActionConfig.RPC_TIMEOUT_SECONDS:g}"]
        self.process = subprocess.Popen(command, env=self.sdk.environment(), stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        self.lines = queue.Queue()
        threading.Thread(target=self._read_lines, args=(self.process.stdout, self.lines), daemon=True,
                         name="arm-action-worker-output").start()
        deadline = time.monotonic() + G1ArmActionConfig.WORKER_START_TIMEOUT_SECONDS
        first = self._next_answer(deadline) or {"type": "error", "message": "no answer in time"}
        if first.get("type") != "ready":
            self.close()
            raise RuntimeError(f"The arm action worker didn't start: {first.get('message')}")
        logger.info("Arm action worker ready on {}", self.interface)


def demo_gesture_service() -> None:
    """Dry run: nothing is sent to a robot."""
    gestures = GestureService(["refusal", "left_hand_win", "right_hand_win"], dry_run=True, settle_seconds=0.0)
    logger.info("{}", gestures.perform("refusal"))
    logger.info("Switching gestures releases first: {}", gestures.perform("left_hand_win"))
    logger.info("Release: {}; status {}", gestures.release(), gestures.status())
    try:
        gestures.perform("hug")
    except ValueError as error:
        logger.info("Refused: {}", error)


def main() -> None:
    use_utf8_output()
    demo_gesture_service()


if __name__ == "__main__":
    main()
