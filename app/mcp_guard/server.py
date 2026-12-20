"""The gate guard's MCP server: the tools a chat model calls to run G1 at the gates.

Every tool runs in a worker thread, so a long call (a walk takes seconds) never holds up another one: stop_robot
answers at once, even mid-walk. Waypoint, gesture and language parameters are enums built from config/site.json, so
a model can only name what the site defines. The rules themselves live in GateGuard, not here."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from typing import Literal

import anyio
from loguru import logger
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from app.application import GuardApplication
from config.settings import G1ArmActionConfig, GuardConfig, use_utf8_output

INSTRUCTIONS = """You run a Unitree G1 humanoid robot guarding a row of access gates.

Normally G1 stands still at its guard point. When the gate system refuses someone (a denied_access event), G1 says
"please wait" as it sets off, walks to the fixed waypoint in front of that gate to block it, and there warns them in
the site's languages while making a gesture (both arms crossed: refusal), held a few seconds. When that gate is clear
again (a cleared event, or you are told so), G1 returns to its guard point.

How to work:
1. Call wait_for_gate_event in a loop to receive gate events.
2. On denied_access: call respond_to_denied_access with the event's waypoint. It says "please wait", walks there,
   then warns and gestures, and returns once the gesture is done. (go_to_waypoint, speak_warning, perform_gesture and
   release_arms do the same steps one by one, if you need them separately.)
3. On cleared for the gate G1 is at: call return_to_guard. It puts the arms down first.
4. If anything looks wrong, or a person asks you to stop, call stop_robot. It stops walking and speaking at once.

G1 only walks to the listed waypoints, one walk at a time, and doesn't gesture while walking; a call that would break
these rules is refused with the reason. Use get_status to see where G1 is and what it is doing."""

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
MOVES_ROBOT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)


def build_mcp(application: GuardApplication) -> MCPServer:
    """One MCP server bound to one gate application."""
    guard, site, events = application.guard, application.site, application.events
    server = MCPServer(name="g1-gate-guard", title="G1 gate guard", instructions=INSTRUCTIONS,
                       version="0.1.0")
    all_waypoints = Literal[tuple(site.waypoints)]
    gate_waypoints = Literal[tuple(name for name in site.waypoints if name != site.guard_waypoint)]
    gestures = Literal[tuple(site.gestures)]
    languages = Literal[tuple(site.languages)]

    async def get_status() -> dict:
        """Where G1 is (guarding, moving, at_waypoint, stopped, error), what it is saying and holding, pending gate
        events, and g1-concierge's view (localized, pose, current goal)."""
        status = await anyio.to_thread.run_sync(guard.status)
        return status

    async def list_waypoints() -> list[dict]:
        """Every waypoint G1 may walk to: what it is for, its gesture, which gates lead to it."""
        listing = guard.waypoints()
        return listing

    async def wait_for_gate_event(timeout_seconds: float = 30.0) -> dict:
        """Wait up to timeout_seconds (at most 60) for the next gate event and return it: type (denied_access or
        cleared), gate_id, waypoint, event_id. Returns {"event": null} when none arrived; call again."""
        event = await anyio.to_thread.run_sync(events.wait, timeout_seconds)
        result = {"event": event}
        return result

    async def respond_to_denied_access(waypoint: str) -> dict:
        """Someone was refused at the gate in front of waypoint: say "please wait" while walking there, then start the
        warning and make that waypoint's gesture, held for its gesture_seconds before the arms go down. Returns when
        that is done, or when G1 couldn't arrive. G1 WALKS."""
        result = await anyio.to_thread.run_sync(guard.respond, waypoint)
        return result

    async def speak_warning(languages: list[str] | None = None) -> dict:
        """Start the warning clips in the given languages (default all the site's languages, in order). Returns at
        once; the clips play one after another, also while G1 walks."""
        result = await anyio.to_thread.run_sync(guard.speak, languages)
        return result

    async def go_to_waypoint(waypoint: str) -> dict:
        """Walk to one waypoint and return when G1 has arrived, failed or been stopped. The arms are put down first.
        G1 WALKS."""
        result = await anyio.to_thread.run_sync(guard.go_to, waypoint)
        return result

    async def perform_gesture(gesture: str) -> dict:
        """Make one of G1's built-in arm gestures (refusal: both arms crossed). Refused while G1 walks."""
        result = await anyio.to_thread.run_sync(guard.gesture, gesture)
        return result

    async def release_arms() -> dict:
        """Put G1's arms back down after a held gesture."""
        result = await anyio.to_thread.run_sync(guard.release_arms)
        return result

    async def return_to_guard() -> dict:
        """Arms down, then walk back to the guard point. G1 WALKS."""
        result = await anyio.to_thread.run_sync(guard.return_to_guard)
        return result

    async def stop_robot() -> dict:
        """Stop walking and speaking now. G1 keeps standing; held arms stay up until release_arms. Not an emergency
        stop: that is the remote control."""
        result = await anyio.to_thread.run_sync(guard.stop)
        return result

    # The enums come from the site file, so they are set here rather than written in the signatures.
    respond_to_denied_access.__annotations__["waypoint"] = gate_waypoints
    go_to_waypoint.__annotations__["waypoint"] = all_waypoints
    perform_gesture.__annotations__["gesture"] = gestures
    # The model picks a gesture by what it looks like, so the description lists every allowed one.
    looks = "; ".join(f"{name}: {G1ArmActionConfig.NOTES.get(name, name)}" for name in site.gestures)
    perform_gesture.__doc__ = (f"Make one of G1's built-in arm gestures ({looks}). Refused while G1 walks. Some "
                               "gestures hold their pose (refusal does) until release_arms, which is safe to call any "
                               "time; G1 also puts its arms down before it walks.")
    speak_warning.__annotations__["languages"] = list[languages] | None
    for tool in (get_status, list_waypoints, wait_for_gate_event):
        server.add_tool(tool, annotations=READ_ONLY)
    for tool in (respond_to_denied_access, speak_warning, go_to_waypoint, perform_gesture, release_arms,
                 return_to_guard, stop_robot):
        server.add_tool(tool, annotations=MOVES_ROBOT)
    return server


def demo_mcp_server() -> None:
    """Dry run: list the tools, then call two of them as a model would."""

    async def run() -> None:
        application = GuardApplication.build("dry_run", walk_seconds=0.3, clip_seconds=0.1, poll_seconds=0.05,
                                            settle_seconds=0.0, hold_seconds=0.3)
        server = build_mcp(application)
        for tool in await server.list_tools():
            logger.info("{}: {}", tool.name, list(tool.input_schema.get("properties", {})))
        result = await server.call_tool("respond_to_denied_access", {"waypoint": "gate_1"})
        logger.info("respond_to_denied_access -> {}", result.content[0].text[:200].replace("\n", " "))
        application.close()

    anyio.run(run)


def main() -> None:
    use_utf8_output()
    logger.info("Mode {}", GuardConfig.MODE)
    demo_mcp_server()


if __name__ == "__main__":
    main()
