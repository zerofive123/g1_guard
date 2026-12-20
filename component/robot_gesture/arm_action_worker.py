"""Run G1's built-in arm actions on request. Started by GestureService as its own process.

A subprocess for the same reason the state reader is one: the Unitree SDK is vendored, not installed, and only the
processes that talk DDS get it on PYTHONPATH. It never publishes motor commands itself: it only asks G1's own motion
controller (service "arm") to run one of its preset actions, the same request the Unitree app sends.

Protocol, one JSON object per line. In on stdin:

    {"request": 1, "command": "execute", "action_id": 22}
    {"request": 2, "command": "list"}

Out on stdout: {"type": "ready"} or {"type": "error", "message": ...} once, then per request
{"request": 1, "ok": true, "code": 0, "data": ...}, also when the request failed (then with "error"). Code 0 is
success; 7404 means G1 isn't in a mode that allows arm actions (it must be standing in main motion control, not
damped). The SDK prints its own errors to stdout too; the service logs whatever line isn't a JSON object."""

from __future__ import annotations

import argparse
import json
import sys


def emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def serve(client, lines) -> None:
    """Answer every request line. client: a G1ArmActionClient (a stand-in in tests)."""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        request = None
        try:
            message = json.loads(line)
            request = message.get("request")
            if message.get("command") == "execute":
                code = client.ExecuteAction(int(message["action_id"]))
                emit({"request": request, "ok": code == 0, "code": code, "data": None})
            elif message.get("command") == "list":
                code, data = client.GetActionList()
                emit({"request": request, "ok": code == 0, "code": code, "data": data})
            else:
                emit({"request": request, "ok": False, "code": -1, "data": None, "error": "unknown command"})
        except Exception as error:  # noqa: BLE001 - one bad request must not end the worker
            # With the request's own number: the service waits for exactly that answer.
            emit({"request": request, "ok": False, "code": -1, "data": None, "error": str(error)})


def main() -> int:
    parser = argparse.ArgumentParser(description="Run G1 built-in arm actions on request (JSON lines on stdin).")
    parser.add_argument("--interface", default="", help="NIC on G1's internal network")
    parser.add_argument("--domain", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=10.0, help="Seconds to wait for one RPC answer")
    arguments = parser.parse_args()
    try:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.g1.arm.g1_arm_action_client import G1ArmActionClient
    except ImportError as error:
        emit({"type": "error", "message": f"The Unitree SDK isn't importable: {error}. Install the transport with "
                                          f"`uv sync --extra robot`; the SDK itself comes from third_party/."})
        return 2
    try:
        ChannelFactoryInitialize(arguments.domain, arguments.interface or None)
        client = G1ArmActionClient()
        client.SetTimeout(arguments.timeout)
        client.Init()
    except Exception as error:  # noqa: BLE001 - reported to the parent, which decides
        emit({"type": "error", "message": f"Could not open DDS on {arguments.interface or 'the default NIC'}: {error}"})
        return 3
    emit({"type": "ready", "interface": arguments.interface})
    serve(client, sys.stdin)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
