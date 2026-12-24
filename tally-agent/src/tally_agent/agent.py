"""Core execution loop coordinating cloud polling, validation, and local Tally calls."""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from typing import Any

from tally_agent.cloud_client import FinPilotCloudClient
from tally_agent.config import AgentSettings
from tally_agent.security import (
    WRITE_OPERATIONS,
    CommandValidationError,
    ExecutionLogger,
    validate_cloud_command,
)
from tally_agent.tally_client import LocalTallyClient


class TallyAgentRunner:
    """Runs heartbeat, command polling, validation, Tally execution, and result reporting."""

    def __init__(
        self,
        *,
        settings: AgentSettings,
        cloud_client: FinPilotCloudClient,
        tally_client: LocalTallyClient,
        execution_logger: ExecutionLogger | None = None,
    ) -> None:
        self.settings = settings
        self.cloud_client = cloud_client
        self.tally_client = tally_client
        self.logger = execution_logger or ExecutionLogger(settings.execution_log_path)

    def run_once(self) -> dict[str, Any]:
        """Execute one heartbeat and process one queued command if available."""
        identity = self.tally_client.identify_company()
        heartbeat_payload = {
            "tally_reachable": identity.reachable,
            "agent_hostname": self.settings.agent_hostname,
            "tally_company_name": identity.company_name,
            "tally_company_guid": identity.company_guid,
            "tally_version": identity.tally_version,
            "error_message": identity.error_message,
        }
        self.cloud_client.send_heartbeat(heartbeat_payload)
        self.logger.log(
            event_type="heartbeat",
            level="INFO" if identity.reachable else "WARNING",
            message=(
                f"Tally online ({identity.company_name})"
                if identity.reachable
                else f"Tally unreachable: {identity.error_message}"
            ),
            details=heartbeat_payload,
        )

        command = self.cloud_client.claim_next_command()
        if command is None:
            return {"heartbeat": heartbeat_payload, "job": None}

        job_id = str(command["id"])
        operation = str(command.get("operation", ""))
        try:
            validate_cloud_command(command)
        except CommandValidationError as exc:
            self.logger.log(
                event_type="command_rejected",
                level="ERROR",
                job_id=job_id,
                operation=operation,
                status="rejected",
                message=str(exc),
            )
            result = self.cloud_client.submit_command_result(
                job_id,
                {
                    "success": False,
                    "error_message": str(exc),
                    "attempts_used": 1,
                },
            )
            return {"heartbeat": heartbeat_payload, "job": result}

        exec_res = self.tally_client.send_xml(str(command["xml_payload"]))
        if not exec_res.success or exec_res.raw_xml is None:
            self.logger.log(
                event_type="tally_execution_failed",
                level="ERROR",
                job_id=job_id,
                operation=operation,
                status="failed",
                message=exec_res.error_message or "Local Tally execution failed.",
                details={"attempts_used": exec_res.attempts_used},
            )
            result = self.cloud_client.submit_command_result(
                job_id,
                {
                    "success": False,
                    "error_message": exec_res.error_message,
                    "attempts_used": exec_res.attempts_used,
                    "duration_ms": exec_res.duration_ms,
                },
            )
            return {"heartbeat": heartbeat_payload, "job": result}

        write_succeeded = True
        write_error: str | None = None
        if operation in WRITE_OPERATIONS:
            try:
                root = ET.fromstring(exec_res.raw_xml)
                created = int((root.findtext(".//CREATED") or "0").strip() or "0")
                altered = int((root.findtext(".//ALTERED") or "0").strip() or "0")
                errors = int((root.findtext(".//ERRORS") or "0").strip() or "0")
                exceptions = int((root.findtext(".//EXCEPTIONS") or "0").strip() or "0")
                line_error = (root.findtext(".//LINEERROR") or "").strip() or None
                if errors > 0 or exceptions > 0 or line_error or (created == 0 and altered == 0):
                    write_succeeded = False
                    if line_error:
                        write_error = line_error
                    elif exceptions > 0:
                        write_error = (
                            f"TallyPrime logged {exceptions} import exception(s) "
                            "(0 created, 0 altered). Check TallyPrime > Alt+O > Exceptions."
                        )
                    elif errors > 0:
                        write_error = f"Tally reported {errors} import error(s)."
                    else:
                        write_error = "Tally created 0 and altered 0 records."
            except ET.ParseError as exc:
                write_succeeded = False
                write_error = f"Malformed Tally response XML: {exc}"

        self.logger.log(
            event_type="command_executed",
            level="INFO" if write_succeeded else "ERROR",
            job_id=job_id,
            operation=operation,
            status="succeeded" if write_succeeded else "failed",
            message=write_error or f"Executed {operation} in {exec_res.duration_ms}ms.",
            details={
                "attempts_used": exec_res.attempts_used,
                "duration_ms": exec_res.duration_ms,
                "external_reference": command.get("external_reference"),
            },
        )
        result = self.cloud_client.submit_command_result(
            job_id,
            {
                "success": write_succeeded,
                "raw_xml_response": exec_res.raw_xml,
                "error_message": write_error,
                "attempts_used": exec_res.attempts_used,
                "duration_ms": exec_res.duration_ms,
            },
        )
        return {"heartbeat": heartbeat_payload, "job": result}

    def run_forever(self, *, max_cycles: int | None = None) -> None:
        """Continuously poll FinPilot Cloud and execute Tally operations."""
        cycles = 0
        while max_cycles is None or cycles < max_cycles:
            try:
                self.run_once()
            except Exception as exc:
                self.logger.log(
                    event_type="runner_error",
                    level="ERROR",
                    message=f"Agent cycle error: {exc}",
                )
            cycles += 1
            if max_cycles is None or cycles < max_cycles:
                time.sleep(self.settings.poll_interval_seconds)
