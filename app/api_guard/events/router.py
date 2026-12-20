"""The gate system's side: post gate events. Plus status and a stop anyone on the LAN can press."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[3]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from fastapi import APIRouter
from loguru import logger

from app.api_guard.dependencies import Application
from app.api_guard.events.schemas import GateEvent
from config.settings import use_utf8_output

router = APIRouter(tags=["gate"])


@router.post("/events")
def post_event(event: GateEvent, application: Application) -> dict:
    """Queued for the chat model, which takes it with wait_for_gate_event."""
    waypoint = application.site.waypoint_for_gate(event.gate_id)
    queued = application.events.add(event.type, event.gate_id, waypoint, event_id=event.event_id, detail=event.detail)
    return queued


@router.get("/status")
def get_status(application: Application) -> dict:
    status = application.guard.status()
    return status


@router.post("/stop")
def stop(application: Application) -> dict:
    """Stop walking and speaking now. Not an emergency stop: that is the remote control."""
    result = application.guard.stop()
    return result


def demo_events_router() -> None:
    from app.guard_main import demo_client

    client = demo_client()
    logger.info("{}", client.post("/api/gate/events", json={"type": "denied_access", "gate_id": "1"}).json())
    unknown = client.post("/api/gate/events", json={"type": "denied_access", "gate_id": "9"})
    logger.info("Unknown gate -> {}", unknown.status_code)


def main() -> None:
    use_utf8_output()
    demo_events_router()


if __name__ == "__main__":
    main()
