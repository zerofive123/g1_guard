"""Gate guard service entry: the MCP endpoint (/mcp) for the chat model and the gate system's webhook (/api/gate), in
one process. Runs on G1's PC2, beside g1-concierge, so it reaches both its REST API and G1's internal DDS network."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from loguru import logger

from app.api_guard.api_main import router as api_router
from app.api_guard.dependencies import register_error_handlers
from app.application import GuardApplication
from app.mcp_guard.server import build_mcp
from config.settings import GuardConfig, PathConfig, use_utf8_output
from util.log_helper import setup_logger


def create_app(application: GuardApplication, token: str = GuardConfig.TOKEN) -> FastAPI:
    """token: when not empty, every request to /mcp and /api/gate must carry "Authorization: Bearer <token>"."""
    mcp = build_mcp(application)
    mcp_app = mcp.streamable_http_app(streamable_http_path=GuardConfig.MCP_PATH, stateless_http=True,
                                      host=GuardConfig.HOST)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            yield
        # Stop nothing on the robot here: a restart must not make G1 move or stop mid-walk on its own.
        application.close()

    web_app = FastAPI(title="G1 gate guard", lifespan=lifespan)
    web_app.state.guard = application

    @web_app.middleware("http")
    async def require_token(request: Request, call_next):
        guarded = request.url.path.startswith((GuardConfig.MCP_PATH, "/api/gate"))
        expected = f"Bearer {token}"
        if token and guarded and not secrets.compare_digest(request.headers.get("authorization", ""), expected):
            return JSONResponse({"detail": "Missing or wrong bearer token"}, status_code=401)
        response = await call_next(request)
        return response

    web_app.include_router(api_router)
    register_error_handlers(web_app)
    # Last, so /api/gate is matched first; the MCP app answers only its own path.
    web_app.mount("/", mcp_app)
    return web_app


def demo_client() -> TestClient:
    """The service in dry run, without a server, for the router demos."""
    application = GuardApplication.build("dry_run", walk_seconds=0.3, clip_seconds=0.1, poll_seconds=0.05,
                                        settle_seconds=0.0, hold_seconds=0.3)
    client = TestClient(create_app(application, token=""))
    return client


def main() -> None:
    use_utf8_output()
    setup_logger(PathConfig.LOG_DIR)
    application = GuardApplication.build()
    logger.info("G1 gate guard ({}): MCP at http://{}:{}{}, gate events at /api/gate/events{}", GuardConfig.MODE,
                GuardConfig.HOST, GuardConfig.PORT, GuardConfig.MCP_PATH,
                "" if GuardConfig.TOKEN else " (no token: anyone on the network can call it)")
    uvicorn.run(create_app(application), host=GuardConfig.HOST, port=GuardConfig.PORT, log_config=None)


if __name__ == "__main__":
    main()
