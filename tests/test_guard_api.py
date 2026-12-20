"""The gate service over HTTP, as the gate system and a chat model's MCP client reach it. Dry run: nothing moves."""

from __future__ import annotations

import json
import unittest

import httpx
from fastapi.testclient import TestClient

from app.application import GuardApplication
from app.guard_main import create_app
from util.concierge_client_helper import ConciergeClientHelper, ConciergeError

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
MCP_HEADERS = {**AUTH, "Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def rpc(client: TestClient, method: str, params: dict, request_id: int) -> dict:
    """One JSON-RPC call to /mcp; the answer comes as one server-sent event."""
    response = client.post("/mcp", headers=MCP_HEADERS,
                           json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
    assert response.status_code == 200, response.text
    events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
    answer = events[-1] if events else response.json()
    return answer


def tool_result(answer: dict) -> dict:
    payload = json.loads(answer["result"]["content"][0]["text"])
    return payload


class GateServiceApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.application = GuardApplication.build("dry_run", walk_seconds=0.2, clip_seconds=0.05, poll_seconds=0.02,
                                                 settle_seconds=0.0, hold_seconds=0.1)
        self.client = TestClient(create_app(self.application, token=TOKEN))
        self.client.__enter__()
        rpc(self.client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "test", "version": "0"}}, 0)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)

    def test_token_is_required(self) -> None:
        self.assertEqual(self.client.post("/mcp", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/gate/events", json={"type": "cleared", "gate_id": "1"}).status_code,
                         401)

    def test_tools_and_their_enums(self) -> None:
        tools = {tool["name"]: tool for tool in rpc(self.client, "tools/list", {}, 1)["result"]["tools"]}
        self.assertEqual(len(tools), 10)
        self.assertEqual(tools["go_to_waypoint"]["inputSchema"]["properties"]["waypoint"]["enum"],
                         ["guard", "gate_1", "gate_2"])
        self.assertEqual(tools["respond_to_denied_access"]["inputSchema"]["properties"]["waypoint"]["enum"],
                         ["gate_1", "gate_2"])
        # Every allowed gesture is in the enum, and the description says what each looks like.
        gesture = tools["perform_gesture"]
        self.assertEqual(gesture["inputSchema"]["properties"]["gesture"]["enum"], self.application.site.gestures)
        self.assertNotIn("turn_back_wave", self.application.site.gestures)
        self.assertIn("face_wave: wave, hand below the head", gesture["description"])
        self.assertTrue(tools["get_status"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["stop_robot"]["annotations"]["readOnlyHint"])

    def test_event_to_response_to_return(self) -> None:
        """The whole scenario: the gate refuses someone, the model responds, the gate clears, G1 goes back."""
        posted = self.client.post("/api/gate/events", headers=AUTH,
                                  json={"type": "denied_access", "gate_id": "2", "event_id": "gate-evt-1"})
        self.assertEqual(posted.json()["waypoint"], "gate_2")
        duplicate = self.client.post("/api/gate/events", headers=AUTH,
                                     json={"type": "denied_access", "gate_id": "2", "event_id": "gate-evt-1"})
        self.assertEqual(duplicate.status_code, 422)
        unknown = self.client.post("/api/gate/events", headers=AUTH, json={"type": "denied_access", "gate_id": "9"})
        self.assertEqual(unknown.status_code, 422)
        event = tool_result(rpc(self.client, "tools/call", {"name": "wait_for_gate_event",
                                                            "arguments": {"timeout_seconds": 1}}, 2))["event"]
        self.assertEqual((event["type"], event["waypoint"]), ("denied_access", "gate_2"))
        responded = tool_result(rpc(self.client, "tools/call", {"name": "respond_to_denied_access",
                                                                "arguments": {"waypoint": event["waypoint"]}}, 3))
        self.assertTrue(responded["ok"])
        self.assertEqual((responded["notice"]["kind"], responded["warning"]["kind"]), ("departure", "warning"))
        self.assertEqual((responded["gesture"]["action_id"], responded["release"]["action_id"]), (22, 99))
        status = self.client.get("/api/gate/status", headers=AUTH).json()
        self.assertEqual((status["state"], status["waypoint"], status["mode"]), ("at_waypoint", "gate_2", "dry_run"))
        self.client.post("/api/gate/events", headers=AUTH, json={"type": "cleared", "gate_id": "2"})
        cleared = tool_result(rpc(self.client, "tools/call", {"name": "wait_for_gate_event",
                                                              "arguments": {"timeout_seconds": 1}}, 4))["event"]
        self.assertEqual(cleared["type"], "cleared")
        back = tool_result(rpc(self.client, "tools/call", {"name": "return_to_guard", "arguments": {}}, 5))
        self.assertEqual((back["ok"], back["state"]), (True, "guarding"))

    def test_refusals_reach_the_model_as_tool_errors(self) -> None:
        answer = rpc(self.client, "tools/call", {"name": "go_to_waypoint", "arguments": {"waypoint": "roof"}}, 6)
        self.assertTrue(answer["result"]["isError"])
        # A G1 built-in the site leaves out (turning round to wave) is refused.
        answer = rpc(self.client, "tools/call", {"name": "perform_gesture", "arguments": {"gesture": "turn_back_wave"}},
                     7)
        self.assertTrue(answer["result"]["isError"])
        nothing = tool_result(rpc(self.client, "tools/call", {"name": "wait_for_gate_event",
                                                              "arguments": {"timeout_seconds": 0.1}}, 8))
        self.assertIsNone(nothing["event"])

    def test_stop_over_rest(self) -> None:
        stopped = self.client.post("/api/gate/stop", headers=AUTH).json()
        self.assertTrue(stopped["stopped"])
        self.assertEqual(self.client.get("/api/gate/status", headers=AUTH).json()["state"], "stopped")


class ConciergeClientTest(unittest.TestCase):
    """The request bodies the real console insists on, and its errors."""

    def test_bodies_and_errors(self) -> None:
        seen = []

        def console(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else None
            seen.append((request.method, request.url.path, body, request.headers.get("origin")))
            if request.url.path == "/api/v1/navigation/start":
                return httpx.Response(409, json={"error": "请先点击“启动速度服务”"})
            return httpx.Response(202, json={"ok": True})

        client = ConciergeClientHelper("http://g1:8085", transport=httpx.MockTransport(console))
        client.stop_all()
        client.start_speech("c" * 32, "denied_access_en.wav")
        with self.assertRaises(ConciergeError) as caught:
            client.start_navigation("a" * 32, "map-1", "session-1", {"x": 1, "y": 2, "yaw": 0.5, "name": "x"})
        self.assertEqual(caught.exception.status, 409)
        self.assertIn("启动速度服务", caught.exception.message)
        self.assertEqual(seen[0][:3], ("POST", "/api/v1/stop", {}))
        self.assertEqual(seen[1][2], {"job_id": "c" * 32, "kind": "speech", "asset": "denied_access_en.wav",
                                      "confirmed": True})
        self.assertEqual(seen[2][2], {"goal_id": "a" * 32, "map_id": "map-1", "session_id": "session-1",
                                      "target": {"x": 1.0, "y": 2.0, "yaw": 0.5}, "confirmed": True})
        # No Origin header: the console refuses one that doesn't match its host.
        self.assertTrue(all(origin is None for *_, origin in seen))

    def test_unreachable_console(self) -> None:
        def down(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        client = ConciergeClientHelper("http://g1:8085", transport=httpx.MockTransport(down))
        with self.assertRaises(ConciergeError) as caught:
            client.status()
        self.assertEqual(caught.exception.status, 0)


if __name__ == "__main__":
    unittest.main()
