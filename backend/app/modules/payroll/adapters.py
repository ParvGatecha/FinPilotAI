"""Configurable Biometric Attendance & Authorized DigiLocker KYC abstractions."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from app.core.exceptions import AppError
from app.modules.payroll.models import AttendanceStatus


@dataclass(frozen=True)
class BiometricPunchRecord:
    employee_code: str
    attendance_date: date
    status: AttendanceStatus
    hours_worked: Decimal
    remarks: str | None = None


class BiometricSystemAdapter(Protocol):
    """Configurable adapter interface for biometric / time-office devices."""

    def fetch_daily_attendance(
        self,
        *,
        organization_id: uuid.UUID,
        from_date: date,
        to_date: date,
    ) -> list[BiometricPunchRecord]: ...


class UnconfiguredBiometricAdapter:
    """Default biometric connector requiring vendor device endpoint configuration."""

    def fetch_daily_attendance(
        self,
        *,
        organization_id: uuid.UUID,
        from_date: date,
        to_date: date,
    ) -> list[BiometricPunchRecord]:
        raise AppError(
            message=(
                "No biometric device integration is configured for this organization. "
                "Use CSV/Excel attendance import or push authenticated device logs."
            ),
            code="BIOMETRIC_ADAPTER_NOT_CONFIGURED",
            status_code=422,
        )


@dataclass(frozen=True)
class DigiLockerAuthSession:
    authorization_url: str
    state_token: str
    provider_name: str


@dataclass(frozen=True)
class DigiLockerKycResult:
    reference_id: str
    verified_name: str | None
    verified_at: datetime
    consent_granted: bool


class DigiLockerKycProvider(Protocol):
    """Authorized DigiLocker OAuth2/PKCE KYC protocol (no Aadhaar numbers collected/stored)."""

    def initiate_consent_flow(
        self,
        *,
        employee_id: uuid.UUID,
        employee_code: str,
        redirect_uri: str,
    ) -> DigiLockerAuthSession: ...

    def exchange_authorization_code(
        self,
        *,
        employee_id: uuid.UUID,
        authorization_code: str,
        code_verifier: str | None = None,
    ) -> DigiLockerKycResult: ...


class UnconfiguredDigiLockerKycProvider:
    """Strict default KYC provider that never fabricates government verification."""

    def initiate_consent_flow(
        self,
        *,
        employee_id: uuid.UUID,
        employee_code: str,
        redirect_uri: str,
    ) -> DigiLockerAuthSession:
        raise AppError(
            message=(
                "Authorized DigiLocker OAuth2 credentials are not configured; "
                "government KYC verification cannot be simulated."
            ),
            code="DIGILOCKER_NOT_CONFIGURED",
            status_code=422,
        )

    def exchange_authorization_code(
        self,
        *,
        employee_id: uuid.UUID,
        authorization_code: str,
        code_verifier: str | None = None,
    ) -> DigiLockerKycResult:
        raise AppError(
            message=(
                "Authorized DigiLocker OAuth2 credentials are not configured; "
                "government KYC verification cannot be simulated."
            ),
            code="DIGILOCKER_NOT_CONFIGURED",
            status_code=422,
        )
