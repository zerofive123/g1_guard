"""Gate events waiting for the chat model: denied_access (someone was refused at a gate) and cleared.

The gate system posts them to the webhook; the model takes them one at a time with wait_for_gate_event. Each event
is handed out once, oldest first, and stays in the history for status."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone

from loguru import logger

from config.settings import GuardConfig, use_utf8_output

EVENT_TYPES = ("denied_access", "cleared")


class GateEventQueue:
    def __init__(self, history: int = GuardConfig.EVENT_HISTORY) -> None:
        self.changed = threading.Condition()
        self.pending: deque[dict] = deque()
        self.history: deque[dict] = deque(maxlen=history)

    def add(self, event_type: str, gate_id: str, waypoint: str, **kwargs) -> dict:
        """kwargs: event_id (the gate system's own, else one is made), detail."""
        if event_type not in EVENT_TYPES:
            raise ValueError(f"Unknown gate event {event_type}; use one of {EVENT_TYPES}")
        event = {"event_id": str(kwargs.get("event_id") or uuid.uuid4().hex), "type": event_type,
                 "gate_id": str(gate_id), "waypoint": waypoint, "detail": str(kwargs.get("detail", "")),
                 "received_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
        with self.changed:
            if any(item["event_id"] == event["event_id"] for item in self.history):
                raise ValueError(f"Gate event {event['event_id']} was already received")
            self.pending.append(event)
            self.history.append(event)
            self.changed.notify_all()
        logger.info("Gate event {} at gate {} -> {}", event_type, gate_id, waypoint)
        return event

    def wait(self, timeout: float) -> dict | None:
        """The oldest event not handed out yet, waiting up to timeout seconds; None when none arrived."""
        deadline = time.monotonic() + max(0.0, min(timeout, GuardConfig.MAX_EVENT_WAIT_SECONDS))
        with self.changed:
            while not self.pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self.changed.wait(remaining)
            event = self.pending.popleft()
        return event

    def snapshot(self) -> dict:
        with self.changed:
            view = {"pending": len(self.pending), "recent": list(self.history)[-5:]}
        return view


def demo_gate_event_queue() -> None:
    queue = GateEventQueue()
    queue.add("denied_access", "1", "gate_1", event_id="demo-1")
    logger.info("Waiting: {}", queue.wait(1.0))
    logger.info("Nothing left: {}", queue.wait(0.1))
    try:
        queue.add("denied_access", "1", "gate_1", event_id="demo-1")
    except ValueError as error:
        logger.info("Refused: {}", error)


def main() -> None:
    use_utf8_output()
    demo_gate_event_queue()


if __name__ == "__main__":
    main()
