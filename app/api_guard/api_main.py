"""Assemble the gate service's REST routes under /api/gate (the MCP endpoint is mounted beside them)."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from fastapi import APIRouter
from loguru import logger

from app.api_guard.events.router import router as events_router
from config.settings import use_utf8_output

router = APIRouter(prefix="/api/gate")
router.include_router(events_router)


def demo_api_main() -> None:
    logger.info("Routes: {}", sorted(route.path for route in router.routes))


def main() -> None:
    use_utf8_output()
    demo_api_main()


if __name__ == "__main__":
    main()
