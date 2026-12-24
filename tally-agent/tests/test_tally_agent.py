"""Unit and integration tests for the local Tally Windows agent and Mock Tally Server."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from mock_tally_server import MockTallyServer, MockTallyState
from tally_agent.agent import TallyAgentRunner
from tally_agent.cloud_client import FinPilotCloudClient
from tally_agent.config import AgentSettings
from tally_agent.security import CommandValidationError, ExecutionLogger, validate_cloud_command
from tally_agent.tally_client import LocalTallyClient


class FakeCloudTransport(httpx.BaseTransport):
    """Captures agent -> cloud outbound requests during agent unit tests."""

    def __init__(self, queued_command: dict[str, object] | None = None) -> None:
        self.heartbeats: list[dict[str, object]] = []
        self.results: list[dict[str, object]] = []
        self.queued_command = queued_command

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-Tally-Agent-Token") == "secret-agent-token"
        if request.url.path.endswith("/agent/heartbeat"):
            self.heartbeats.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"status": "online"})
        if request.url.path.endswith("/agent/commands/next"):
            if self.queued_command is None:
                return httpx.Response(204)
            cmd = self.queued_command
            self.queued_command = None
            return httpx.Response(200, json=cmd)
        if request.url.path.endswith("/result"):
            body = json.loads(request.content.decode("utf-8"))
            self.results.append(body)
            return httpx.Response(200, json={"id": "job-1", "status": "succeeded", **body})
        return httpx.Response(404)


def _make_settings(tmp_path: Path, tally_url: str) -> AgentSettings:
    host_port = tally_url.removeprefix("http://")
    host, port = host_port.split(":")
    return AgentSettings(
        finpilot_api_base_url="https://cloud.finpilot.test/api/v1",
        finpilot_connection_id=str(uuid.uuid4()),
        finpilot_agent_token=SecretStr("secret-agent-token"),
        tally_host=f"http://{host}",
        tally_port=int(port),
        tally_timeout_seconds=0.5,
        tally_max_retries=3,
        tally_retry_backoff_seconds=0.05,
        execution_log_path=tmp_path / "exec.jsonl",
    )


def test_agent_company_identification_and_retry_on_transient_error(tmp_path: Path) -> None:
    state = MockTallyState(fail_next_n_requests=2)
    with MockTallyServer(state) as server:
        settings = _make_settings(tmp_path, server.url)
        tally_client = LocalTallyClient(
            base_url=settings.tally_base_url,
            timeout_seconds=1.0,
            max_retries=3,
            backoff_seconds=0.02,
        )
        identity = tally_client.identify_company()
        assert identity.reachable is True
        assert identity.company_name == "FinPilot Synthetic Traders Pvt Ltd"
        assert identity.company_guid == "tally-comp-guid-001"
        assert state.request_count == 3


def test_agent_handles_timeout_and_connection_interruption(tmp_path: Path) -> None:
    # 1. Timeout handling
    slow_state = MockTallyState(delay_seconds=0.6)
    with MockTallyServer(slow_state) as server:
        tally_client = LocalTallyClient(
            base_url=server.url,
            timeout_seconds=0.15,
            max_retries=2,
            backoff_seconds=0.01,
        )
        res = tally_client.send_xml("<ENVELOPE/>")
        assert res.success is False
        assert res.attempts_used == 2
        assert res.error_message is not None

    # 2. Connection drop followed by recovery on retry
    drop_state = MockTallyState(drop_next_connection=True)
    with MockTallyServer(drop_state) as server:
        tally_client = LocalTallyClient(
            base_url=server.url,
            timeout_seconds=1.0,
            max_retries=2,
            backoff_seconds=0.01,
        )
        identity = tally_client.identify_company()
        assert identity.reachable is True


def test_agent_security_blocks_disallowed_and_unapproved_commands(tmp_path: Path) -> None:
    with pytest.raises(CommandValidationError):
        validate_cloud_command({"operation": "drop_database", "xml_payload": "<A/>"})

    with pytest.raises(CommandValidationError):
        validate_cloud_command(
            {
                "operation": "post_sales_voucher",
                "direction": "write",
                "xml_payload": "<ENVELOPE/>",
                "approval_request_id": None,
                "idempotency_key": "k1",
            }
        )

    # Secrets are redacted in local execution logs
    log_path = tmp_path / "exec.jsonl"
    logger = ExecutionLogger(log_path)
    logger.log(
        event_type="auth_check",
        message="Testing redaction",
        details={"agent_token": "super-secret-value"},
    )
    content = log_path.read_text(encoding="utf-8")
    assert "super-secret-value" not in content
    assert "[REDACTED]" in content


def test_agent_runner_executes_approved_voucher_and_logs_locally(tmp_path: Path) -> None:
    xml_payload = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME></REQUESTDESC>"
        "<REQUESTDATA><TALLYMESSAGE><VOUCHER VCHTYPE='Sales' ACTION='Create'>"
        "<VOUCHERTYPENAME>Sales</VOUCHERTYPENAME><REFERENCE>INV-1001</REFERENCE>"
        "</VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )
    command = {
        "id": str(uuid.uuid4()),
        "operation": "post_sales_voucher",
        "direction": "write",
        "approval_request_id": str(uuid.uuid4()),
        "idempotency_key": "idem-1001",
        "external_reference": "INV-1001",
        "xml_payload": xml_payload,
    }
    cloud_transport = FakeCloudTransport(queued_command=command)

    with MockTallyServer() as server:
        settings = _make_settings(tmp_path, server.url)
        runner = TallyAgentRunner(
            settings=settings,
            cloud_client=FinPilotCloudClient(settings=settings, transport=cloud_transport),
            tally_client=LocalTallyClient(
                base_url=settings.tally_base_url,
                timeout_seconds=1.0,
                max_retries=2,
                backoff_seconds=0.01,
            ),
        )
        outcome = runner.run_once()
        assert outcome["heartbeat"]["tally_reachable"] is True
        assert len(cloud_transport.results) == 1
        assert cloud_transport.results[0]["success"] is True
        assert settings.execution_log_path.exists()
