"""Project configuration, split by domain."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def use_utf8_output() -> None:
    """Let consoles print non-ASCII text (the console's Chinese messages); entry points call this first."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


class PathConfig:
    BASE_DIR = BASE_DIR
    OUTPUT_DIR = BASE_DIR / "output"
    LOG_DIR = OUTPUT_DIR / "logs"
    # Demos write here and only here.
    DEMO_DIR = OUTPUT_DIR / "demo"
    # The Unitree SDK is vendored, not installed: only the subprocess that talks DDS gets it on PYTHONPATH.
    SDK_DIR = BASE_DIR / "third_party" / "unitree_sdk2_python"


class GuardConfig:
    """The gate guard service: an MCP server a chat model calls, plus a webhook the gate system posts events to.

    MODE "dry_run" simulates g1-concierge and the arm actions, so a chat model can be wired up and rehearsed with
    nothing moving. "live" drives the real G1. Change it here, by hand, on the robot's PC2."""

    MODE = "dry_run"
    HOST = "0.0.0.0"
    PORT = int(os.getenv("G1_GUARD_PORT", "8095"))
    MCP_PATH = "/mcp"
    LOG_LEVEL = "INFO"
    # When set, every MCP and webhook request must carry "Authorization: Bearer <token>".
    TOKEN = os.getenv("G1_GUARD_TOKEN", "")
    # Waypoints, which gate maps to which waypoint, allowed gestures, the warning clips: edit on site.
    SITE_FILE = BASE_DIR / "config" / "site.json"
    # The NIC on G1's internal network as seen from PC2, where this service runs (the built-in actions go over DDS).
    DDS_INTERFACE = os.getenv("G1_DDS_INTERFACE", "eth0")
    DDS_DOMAIN_ID = 0
    MAX_EVENT_WAIT_SECONDS = 60.0
    EVENT_HISTORY = 100
    # Dry run: how long a simulated walk and a simulated clip take.
    DRY_RUN_WALK_SECONDS = 2.0
    DRY_RUN_CLIP_SECONDS = 1.0


class ConciergeConfig:
    """g1-concierge, the console on G1's PC2 that owns localization, navigation and speech playback. The guard moves
    G1 only through its REST API (its own docs say external systems must)."""

    BASE_URL = os.getenv("G1_CONCIERGE_URL", "http://127.0.0.1:8085")
    REQUEST_TIMEOUT_SECONDS = 10.0
    POLL_SECONDS = 0.5
    # The velocity service runs its own checks before it reports running.
    VELOCITY_START_TIMEOUT_SECONDS = 60.0
    # The console gives up on a goal after 120 s (navigation_timeout_s); wait a little longer than that.
    NAVIGATION_TIMEOUT_SECONDS = 150.0
    SPEECH_TIMEOUT_SECONDS = 90.0
    # Cutting a round short (the departure notice when G1 arrives): one poll plus the stop request.
    SPEECH_STOP_TIMEOUT_SECONDS = 5.0


class G1ArmActionConfig:
    """G1's built-in arm actions, run by its own motion controller (service "arm", G1ArmActionClient). IDs as measured
    on G1 firmware by github.com/mkrcek/unitree-g1-arm-actions-ros2; the SDK's own table stops at 27. IDs change
    between firmware versions: check with GetActionList on the robot before relying on one."""

    ACTIONS = {
        "turn_back_wave": 1, "two_hand_kiss": 11, "left_kiss": 12, "right_kiss": 13, "hands_up": 15, "clap": 17,
        "high_five": 18, "hug": 19, "heart": 20, "right_heart": 21, "refusal": 22, "right_hand_up": 23,
        "ultraman_ray": 24, "face_wave": 25, "high_wave": 26, "shake_hand": 27, "left_hand_win": 28,
        "right_hand_win": 29, "both_hands_win": 30, "right_hand_on_heart": 33,
    }
    # What each gesture looks like, for the chat model (sent in perform_gesture's description, so English only).
    # Taken from the firmware's own action names (GetActionList).
    NOTES = {
        "turn_back_wave": "turn around and wave", "two_hand_kiss": "blow a kiss with both hands",
        "left_kiss": "blow a kiss with the left hand", "right_kiss": "blow a kiss with the right hand",
        "hands_up": "raise both hands", "clap": "clap the hands", "high_five": "hold up a hand for a high five",
        "hug": "open both arms for a hug", "heart": "make a heart with both arms",
        "right_heart": "make a heart with the right hand", "refusal": "cross both arms: no entry",
        "right_hand_up": "raise the right hand", "ultraman_ray": "Ultraman's ray pose, playful",
        "face_wave": "wave, hand below the head", "high_wave": "wave, hand above the head",
        "shake_hand": "hold out the right hand to shake hands", "left_hand_win": "raise the left fist in victory",
        "right_hand_win": "raise the right fist in victory", "both_hands_win": "raise both fists in victory",
        "right_hand_on_heart": "right hand on the heart",
    }
    # Puts the arms back; no visible motion when nothing is held.
    RELEASE_ID = 99
    RPC_TIMEOUT_SECONDS = 10.0
    # How long the service waits for the worker's answer: the RPC's own timeout plus a margin. With no answer by
    # then the worker is ended (it may be stuck in a DDS call) and the next request starts a fresh one.
    ANSWER_TIMEOUT_SECONDS = RPC_TIMEOUT_SECONDS + 5.0
    # Starting the worker: importing the SDK and opening DDS.
    WORKER_START_TIMEOUT_SECONDS = 30.0
    # After a release, before G1 walks: the arms need a moment to come down.
    RELEASE_SETTLE_SECONDS = 1.5


def demo_settings() -> None:
    print(f"Mode {GuardConfig.MODE}; MCP http://{GuardConfig.HOST}:{GuardConfig.PORT}{GuardConfig.MCP_PATH}")
    print(f"g1-concierge {ConciergeConfig.BASE_URL}; DDS on {GuardConfig.DDS_INTERFACE}; token set "
          f"{bool(GuardConfig.TOKEN)}")


def main() -> None:
    use_utf8_output()
    demo_settings()


if __name__ == "__main__":
    main()
