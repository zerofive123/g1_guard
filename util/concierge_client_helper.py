"""Talk to g1-concierge's REST API (the console on G1's PC2): status, POIs, velocity service, goals, stop, speech.

Thin on purpose: one method per endpoint, JSON in and out, the console's {"error": ...} raised as ConciergeError.
Request rules from its docs: JSON bodies (an empty POST sends {}), no Origin header, 202 means accepted and the
result is polled from status."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import httpx
from loguru import logger

from config.settings import ConciergeConfig, use_utf8_output


class ConciergeError(RuntimeError):
    """The console refused or failed; status is its HTTP code (409 busy, 422 bad request, 503 not ready)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"g1-concierge {status}: {message}")
        self.status = status
        self.message = message


class ConciergeClientHelper:
    def __init__(self, base_url: str = ConciergeConfig.BASE_URL, **kwargs) -> None:
        """kwargs: timeout (seconds), transport (an httpx transport, for tests)."""
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(base_url=self.base_url, timeout=kwargs.get("timeout",
                                                                              ConciergeConfig.REQUEST_TIMEOUT_SECONDS),
                                   transport=kwargs.get("transport"), headers={"Accept": "application/json"})

    def status(self) -> dict:
        """The whole console snapshot: navigation (ready, map, session, pose, execution), task, localization…"""
        snapshot = self._call("GET", "/api/v1/status")
        return snapshot

    def pois(self) -> dict:
        """The current map, session, readiness, pose, and its points [{id, name, x, y, yaw}]."""
        points = self._call("GET", "/api/v1/pois")
        return points

    def start_velocity(self) -> dict:
        result = self._call("POST", "/api/v1/navigation/velocity/start", {})
        return result

    def start_navigation(self, goal_id: str, map_id: str, session_id: str, target: dict) -> dict:
        """One goal; goal_id is 32 lowercase hex and single-use. G1 WALKS."""
        body = {"goal_id": goal_id, "map_id": map_id, "session_id": session_id,
                "target": {axis: float(target[axis]) for axis in ("x", "y", "yaw")}, "confirmed": True}
        result = self._call("POST", "/api/v1/navigation/start", body)
        return result

    def cancel_navigation(self, goal_id: str) -> dict:
        result = self._call("POST", f"/api/v1/navigation/{goal_id}/cancel", {})
        return result

    def stop_all(self) -> dict:
        """The console's Stop robot: tours, goals, velocity service, previews. G1 keeps standing."""
        result = self._call("POST", "/api/v1/stop", {})
        return result

    def start_speech(self, job_id: str, asset: str) -> dict:
        """Play one stored speech clip on G1's speaker; job_id is 32 lowercase hex and single-use."""
        body = {"job_id": job_id, "kind": "speech", "asset": asset, "confirmed": True}
        result = self._call("POST", "/api/v1/tasks/preview", body)
        return result

    def speech_status(self) -> dict:
        result = self._call("GET", "/api/v1/tasks/preview")
        return result

    def stop_speech(self, job_id: str) -> dict:
        result = self._call("POST", "/api/v1/tasks/preview/stop", {"job_id": job_id})
        return result

    def close(self) -> None:
        self.client.close()

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            response = self.client.request(method, path, json=body)
        except httpx.HTTPError as error:
            raise ConciergeError(0, f"can't reach {self.base_url}: {error}") from error
        try:
            payload = response.json()
        except ValueError:
            payload = {"error": response.text[:200]}
        if response.status_code >= 400:
            message = payload.get("error") or payload.get("detail") or response.reason_phrase
            raise ConciergeError(response.status_code, str(message))
        return payload


def demo_concierge_client_helper() -> None:
    """Asks the console for its status; read only. Says plainly when no console is reachable."""
    client = ConciergeClientHelper()
    try:
        snapshot = client.status()
        navigation = snapshot.get("navigation", {})
        logger.info("Console at {}: ready {}, velocity {}", client.base_url, navigation.get("ready"),
                    navigation.get("execution", {}).get("velocity_state"))
    except ConciergeError as error:
        logger.info("{}", error)
    finally:
        client.close()


def main() -> None:
    use_utf8_output()
    demo_concierge_client_helper()


if __name__ == "__main__":
    main()
