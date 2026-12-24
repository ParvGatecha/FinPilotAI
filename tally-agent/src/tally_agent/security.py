"""Command validation, operation allowlist, and redacted local execution logging."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

READ_OPERATIONS: frozenset[str] = frozenset(
    {
        "fetch_company_info",
        "fetch_chart_of_accounts",
        "fetch_ledgers",
        "fetch_groups",
        "fetch_stock_items",
        "fetch_sales_vouchers",
        "fetch_purchase_vouchers",
        "fetch_journal_vouchers",
        "fetch_payment_vouchers",
        "fetch_receipt_vouchers",
        "fetch_outstanding_receivables",
        "fetch_outstanding_payables",
    }
)

WRITE_OPERATIONS: frozenset[str] = frozenset(
    {
        "post_sales_voucher",
        "post_purchase_voucher",
        "post_journal_voucher",
        "post_payment_voucher",
        "post_receipt_voucher",
        "post_credit_note",
        "post_debit_note",
        "create_ledger",
    }
)

ALLOWED_OPERATIONS: frozenset[str] = READ_OPERATIONS | WRITE_OPERATIONS

_SENSITIVE_KEYS = frozenset({"token", "secret", "password", "authorization", "agent_token"})


class CommandValidationError(ValueError):
    """Raised when an incoming cloud command violates local agent security policy."""


def validate_cloud_command(command: dict[str, Any]) -> None:
    """Validate that an incoming cloud job is allowlisted, safe, and approved for writes."""
    operation = str(command.get("operation") or "")
    if operation not in ALLOWED_OPERATIONS:
        raise CommandValidationError(f"Operation '{operation}' is not in the agent allowlist.")

    xml_payload = str(command.get("xml_payload") or "")
    if not xml_payload.strip():
        raise CommandValidationError("Command is missing xml_payload.")

    lowered = xml_payload.lstrip()[:250].lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise CommandValidationError("XML payload contains forbidden DTD/ENTITY declaration.")

    direction = str(command.get("direction") or "")
    if operation in WRITE_OPERATIONS or direction == "write":
        if not command.get("approval_request_id"):
            raise CommandValidationError(
                "Refusing write operation without mandatory approval_request_id."
            )
        if not command.get("idempotency_key"):
            raise CommandValidationError(
                "Refusing write operation without mandatory idempotency_key."
            )


def _redact(data: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in data.items():
        if any(marker in key.lower() for marker in _SENSITIVE_KEYS):
            cleaned[key] = "[REDACTED]"
        elif isinstance(value, dict):
            cleaned[key] = _redact(value)
        else:
            cleaned[key] = value
    return cleaned


class ExecutionLogger:
    """Appends structured JSONL execution audit entries on the local Windows host."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def log(
        self,
        *,
        event_type: str,
        level: str = "INFO",
        job_id: str | None = None,
        operation: str | None = None,
        status: str | None = None,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        record = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": level,
            "event_type": event_type,
            "job_id": job_id,
            "operation": operation,
            "status": status,
            "message": message,
            "details": _redact(details) if details else None,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
