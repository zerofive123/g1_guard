"""The site file (config/site.json): waypoints, which gate maps to which waypoint, gestures, speech clips (the
"please wait" notice played as G1 sets off for a gate, and the warning played at the gate).

Read and cross-checked once at start, so a typo (a gate pointing at a waypoint that doesn't exist, a waypoint
gesture that isn't allowed, a language without a clip) stops the service before a chat model ever sees it."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import json
import re

from loguru import logger

from config.settings import G1ArmActionConfig, GuardConfig, use_utf8_output

# A clip as g1-concierge lists and plays it: its file name, with .wav (its upload stores <name>.wav, the name being
# letters, digits, _ and -, up to 64 characters). Without .wav g1-concierge answers 422.
CLIP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.wav")
# The longest a waypoint may hold its gesture before G1 puts its arms down (gesture_seconds).
MAX_GESTURE_SECONDS = 60.0


class GateSite:
    def __init__(self, payload: dict) -> None:
        if payload.get("schema_version") != 1:
            raise ValueError(f"Unsupported gate site schema {payload.get('schema_version')}; expected 1")
        self.waypoints: dict[str, dict] = payload["waypoints"]
        self.guard_waypoint: str = payload["guard_waypoint"]
        self.gates: dict[str, str] = {str(gate): waypoint for gate, waypoint in payload.get("gates", {}).items()}
        self.gestures: list[str] = list(payload.get("gestures", []))
        self.languages: list[str] = list(payload["warning"]["languages"])
        # The warning, played at the gate while G1 gestures.
        self.clips: dict[str, str] = payload["warning"]["clips"]
        # Optional: the "please wait" notice, played as G1 sets off for a gate; empty means G1 walks there silently.
        self.departure_clips: dict[str, str] = payload["warning"].get("departure_clips", {})
        problems = []
        if self.guard_waypoint not in self.waypoints:
            problems.append(f"guard_waypoint {self.guard_waypoint} isn't a waypoint")
        for name, waypoint in self.waypoints.items():
            if not waypoint.get("poi"):
                problems.append(f"waypoint {name} names no POI")
            gesture = waypoint.get("gesture")
            if gesture and gesture not in self.gestures:
                problems.append(f"waypoint {name} uses gesture {gesture}, which isn't in gestures")
            seconds = waypoint.get("gesture_seconds")
            number = isinstance(seconds, (int, float)) and not isinstance(seconds, bool)
            if seconds is not None and (not gesture or not number or not 0 < seconds <= MAX_GESTURE_SECONDS):
                problems.append(f"waypoint {name}: gesture_seconds needs a gesture and a number of seconds in "
                                f"(0, {MAX_GESTURE_SECONDS:g}]")
        problems += [f"gate {gate} points at unknown waypoint {waypoint}" for gate, waypoint in self.gates.items()
                     if waypoint not in self.waypoints]
        problems += [f"gesture {name} isn't a known G1 built-in action" for name in self.gestures
                     if name not in G1ArmActionConfig.ACTIONS]
        problems += [f"language {language} has no clip" for language in self.languages if not self.clips.get(language)]
        if self.departure_clips:
            problems += [f"language {language} has no departure clip" for language in self.languages
                         if not self.departure_clips.get(language)]
        # A clip is named as g1-concierge lists it, with .wav.
        named = list(self.clips.items()) + list(self.departure_clips.items())
        problems += [f"clip {clip!r} ({language}) must be its file name in g1-concierge, like warning_{language}.wav"
                     for language, clip in named if clip and not CLIP_NAME.fullmatch(clip)]
        if problems:
            raise ValueError("config/site.json: " + "; ".join(problems))

    @classmethod
    def load(cls, path: Path = GuardConfig.SITE_FILE) -> GateSite:
        site = cls(json.loads(Path(path).read_text(encoding="utf-8")))
        return site

    def waypoint_for_gate(self, gate_id: str) -> str:
        if str(gate_id) not in self.gates:
            raise ValueError(f"Gate {gate_id} isn't configured; known gates: {sorted(self.gates)}")
        waypoint = self.gates[str(gate_id)]
        return waypoint

    def listing(self) -> list[dict]:
        """For the chat model: every waypoint, what it is for, its gesture and how long it is held, which gates lead
        to it."""
        listing = [{"name": name, "description": waypoint.get("description", ""), "gesture": waypoint.get("gesture"),
                    "gesture_seconds": waypoint.get("gesture_seconds"), "guard": name == self.guard_waypoint,
                    "gates": sorted(gate for gate, target in self.gates.items() if target == name)}
                   for name, waypoint in self.waypoints.items()]
        return listing


def demo_gate_site() -> None:
    site = GateSite.load()
    logger.info("Guard {}, gates {}, languages {}", site.guard_waypoint, site.gates, site.languages)
    for entry in site.listing():
        logger.info("  {}", entry)


def main() -> None:
    use_utf8_output()
    demo_gate_site()


if __name__ == "__main__":
    main()
