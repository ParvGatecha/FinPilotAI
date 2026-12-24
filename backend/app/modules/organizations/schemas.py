"""Pydantic schemas for organizations, companies, and company settings."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class OrganizationCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    slug: str | None = Field(default=None, min_length=2, max_length=120)
    legal_name: str | None = Field(default=None, max_length=250)
    base_currency: str = Field(default="INR", min_length=3, max_length=3)
    country: str = Field(default="IN", min_length=2, max_length=2)
    timezone: str = Field(default="Asia/Kolkata", min_length=2, max_length=64)
    fiscal_year_start_month: int = Field(default=4, ge=1, le=12)


class OrganizationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    legal_name: str | None = Field(default=None, max_length=250)
    base_currency: str | None = Field(default=None, min_length=3, max_length=3)
    country: str | None = Field(default=None, min_length=2, max_length=2)
    timezone: str | None = Field(default=None, min_length=2, max_length=64)
    fiscal_year_start_month: int | None = Field(default=None, ge=1, le=12)


class OrganizationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    legal_name: str | None
    base_currency: str
    country: str
    timezone: str
    fiscal_year_start_month: int
    is_active: bool
    role: str | None = None
    created_at: datetime


class CompanySettingPayload(BaseModel):
    fiscal_year_start_month: int = Field(default=4, ge=1, le=12)
    accounting_method: Literal["accrual", "cash"] = "accrual"
    invoice_prefix: str = Field(default="INV", min_length=1, max_length=24)
    next_invoice_number: int = Field(default=1, ge=1)
    gst_enabled: bool = True
    tds_enabled: bool = True
    require_maker_checker: bool = True
    default_payment_terms_days: int = Field(default=30, ge=0, le=365)


class CompanySettingUpdate(BaseModel):
    fiscal_year_start_month: int | None = Field(default=None, ge=1, le=12)
    accounting_method: Literal["accrual", "cash"] | None = None
    invoice_prefix: str | None = Field(default=None, min_length=1, max_length=24)
    next_invoice_number: int | None = Field(default=None, ge=1)
    gst_enabled: bool | None = None
    tds_enabled: bool | None = None
    require_maker_checker: bool | None = None
    default_payment_terms_days: int | None = Field(default=None, ge=0, le=365)


class CompanySettingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    company_id: uuid.UUID
    fiscal_year_start_month: int
    accounting_method: str
    invoice_prefix: str
    next_invoice_number: int
    gst_enabled: bool
    tds_enabled: bool
    require_maker_checker: bool
    default_payment_terms_days: int


class CompanyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    legal_name: str = Field(min_length=2, max_length=250)
    code: str = Field(min_length=2, max_length=32)
    tax_id: str | None = Field(default=None, max_length=64)
    pan: str | None = Field(default=None, max_length=32)
    registration_number: str | None = Field(default=None, max_length=64)
    base_currency: str = Field(default="INR", min_length=3, max_length=3)
    country: str = Field(default="IN", min_length=2, max_length=2)
    address_line1: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=120)
    state: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=32)
    is_default: bool = False
    settings: CompanySettingPayload | None = None


class CompanyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    legal_name: str
    code: str
    tax_id: str | None
    pan: str | None
    registration_number: str | None
    base_currency: str
    country: str
    address_line1: str | None
    city: str | None
    state: str | None
    postal_code: str | None
    is_default: bool
    is_active: bool
    created_at: datetime
    settings: CompanySettingResponse | None = None
