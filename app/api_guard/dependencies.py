"""The guard's application on app.state, for the routes, and service errors as HTTP answers."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from typing import Annotated, cast

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from loguru import logger

from app.application import GuardApplication
from component.gate_guard import GateBusy
from config.settings import use_utf8_output
from util.concierge_client_helper import ConciergeError

# GateBusy before RuntimeError: Starlette picks the handler of the closest class.
STATUS_BY_ERROR = {GateBusy: 409, ValueError: 422, FileNotFoundError: 404, TimeoutError: 504, ConciergeError: 502,
                   RuntimeError: 409}


def get_application(request: Request) -> GuardApplication:
    application = cast(GuardApplication, request.app.state.guard)
    return application


Application = Annotated[GuardApplication, Depends(get_application)]


def register_error_handlers(app: FastAPI) -> None:
    for error_type, status in STATUS_BY_ERROR.items():
        app.add_exception_handler(error_type, _handler(status))


def _handler(status: int):
    async def handle(request: Request, error: Exception) -> JSONResponse:
        detail = str(error) or type(error).__name__
        logger.warning("{} {} -> {}: {}", request.method, request.url.path, status, detail)
        response = JSONResponse({"detail": detail}, status_code=status)
        return response

    return handle


def demo_dependencies() -> None:
    from fastapi.testclient import TestClient

    app = FastAPI()
    register_error_handlers(app)

    @app.get("/busy")
    def busy():
        raise GateBusy("G1 is already walking")

    response = TestClient(app).get("/busy")
    logger.info("{} {}", response.status_code, response.json())


def main() -> None:
    use_utf8_output()
    demo_dependencies()


if __name__ == "__main__":
    main()
