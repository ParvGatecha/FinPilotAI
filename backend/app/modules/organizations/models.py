"""Organization, company, and company settings models."""

import uuid

from sqlalchemy import (
    JSON,
    Boolean,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin


class Organization(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Top-level tenant boundary. Every business record belongs to an organization."""

    __tablename__ = "organizations"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    legal_name: Mapped[str | None] = mapped_column(String(250), nullable=True)
    base_currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    country: Mapped[str] = mapped_column(String(2), nullable=False, default="IN")
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Kolkata")
    fiscal_year_start_month: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Company(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Legal entity / company operating inside an organization."""

    __tablename__ = "companies"
    __table_args__ = (UniqueConstraint("organization_id", "code", name="uq_company_org_code"),)

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    legal_name: Mapped[str] = mapped_column(String(250), nullable=False)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    tax_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pan: Mapped[str | None] = mapped_column(String(32), nullable=True)
    registration_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    base_currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    country: Mapped[str] = mapped_column(String(2), nullable=False, default="IN")
    address_line1: Mapped[str | None] = mapped_column(String(255), nullable=True)
    city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    state: Mapped[str | None] = mapped_column(String(120), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class CompanySetting(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Per-company accounting, tax, and maker-checker workflow settings."""

    __tablename__ = "company_settings"

    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    fiscal_year_start_month: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    accounting_method: Mapped[str] = mapped_column(String(24), nullable=False, default="accrual")
    invoice_prefix: Mapped[str] = mapped_column(String(24), nullable=False, default="INV")
    next_invoice_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    gst_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    tds_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    require_maker_checker: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    default_payment_terms_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    extra_settings: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
