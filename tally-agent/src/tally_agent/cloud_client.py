"""Authenticated outbound HTTPS client communicating with FinPilot AI Cloud."""

from __future__ import annotations

from typing import Any

import httpx

from tally_agent.config import AgentSettings


class FinPilotCloudClient:
    """Sends outbound authenticated requests from the customer network to FinPilot Cloud."""

    def __init__(
        self,
        settings: AgentSettings,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.base_url = settings.finpilot_api_base_url.rstrip("/")
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        return {
            "X-Tally-Connection-ID": self.settings.finpilot_connection_id,
            "X-Tally-Agent-Token": self.settings.finpilot_agent_token.get_secret_value(),
            "Content-Type": "application/json",
        }

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            headers=self._headers(),
            timeout=httpx.Timeout(15.0),
            transport=self._transport,
        )

    def send_heartbeat(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._client() as client:
            resp = client.post("/integrations/tally/agent/heartbeat", json=payload)
            resp.raise_for_status()
            return dict(resp.json())

    def claim_next_command(self) -> dict[str, Any] | None:
        with self._client() as client:
            resp = client.post("/integrations/tally/agent/commands/next")
            if resp.status_code == 204:
                return None
            resp.raise_for_status()
            return dict(resp.json())

    def submit_command_result(self, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._client() as client:
            resp = client.post(
                f"/integrations/tally/agent/commands/{job_id}/result",
                json=payload,
            )
            resp.raise_for_status()
            return dict(resp.json())
