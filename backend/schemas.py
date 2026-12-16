from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ChargeInput(BaseModel):
    provider: str = Field(min_length=1, max_length=80)
    source_key: str = Field(min_length=1, max_length=240)
    usage_date: date
    amount: Decimal
    currency: str = Field(min_length=3, max_length=3)
    charge_type: Literal["usage", "recurring", "credit", "refund", "tax", "adjustment"] = "usage"
    resource_external_id: str | None = None
    subscription_external_id: str | None = None
    invoice_id: str | None = None

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str):
        return value.upper()

    @field_validator("amount")
    @classmethod
    def normalize_amount(cls, value: Decimal):
        return value.quantize(Decimal("0.00000001"))


class ImportInput(BaseModel):
    source: str = Field(min_length=1, max_length=100)
    records: list[ChargeInput] = Field(min_length=1, max_length=10000)


class SubscriptionPatch(BaseModel):
    """A partial change from a row action: only the fields sent are applied."""
    model_config = ConfigDict(str_strip_whitespace=True)
    owner: str | None = Field(default=None, max_length=160)
    owner_subject: UUID | None = None
    department: str | None = Field(default=None, max_length=100)
    category: str | None = Field(default=None, max_length=80)
    status: Literal["active", "inactive", "cancelled", "archived"] | None = None
    recurring_amount: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=4)
    reminder_days: int | None = Field(default=None, ge=1, le=365)
    renewal_date: date | None = Field(default=None, ge=date(1900, 1, 1))
    start_date: date | None = Field(default=None, ge=date(1900, 1, 1))
    end_date: date | None = Field(default=None, ge=date(1900, 1, 1))
    cost_status: Literal["confirmed", "estimated"] | None = None


class SubscriptionInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    provider: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    owner: str | None = Field(default=None, max_length=160)
    owner_subject: UUID | None = None
    license_key: str | None = Field(default=None, max_length=240)
    department: str | None = Field(default=None, max_length=100)
    category: str | None = Field(default=None, max_length=80)
    status: Literal["active", "inactive", "cancelled", "archived"] | None = None
    renewal_date: date | None = Field(default=None, ge=date(1900, 1, 1))
    recurring_amount: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=4)
    currency: str = Field(default="USD", pattern=r"^[A-Za-z]{3}$")
    billing_cycle: Literal["monthly", "annual"] = "monthly"
    pricing_basis: Literal["flat", "per_seat", "usage_based"] = "flat"
    seats: int | None = Field(default=None, ge=1, le=1000000)
    cost_status: Literal["confirmed", "estimated"] = "estimated"
    reminder_days: int = Field(default=30, ge=1, le=365)
    start_date: date | None = Field(default=None, ge=date(1900, 1, 1))
    end_date: date | None = Field(default=None, ge=date(1900, 1, 1))

    @model_validator(mode="after")
    def validate_pricing(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("End date must be on or after the start date")
        if self.pricing_basis == "per_seat" and self.seats is None:
            raise ValueError("Seat count is required for per-seat pricing")
        if self.pricing_basis != "per_seat":
            self.seats = None
        if self.pricing_basis == "usage_based" and self.recurring_amount is not None:
            raise ValueError("Usage-based subscriptions are priced from recorded charges")
        return self


class RenewalDecisionInput(BaseModel):
    decision: Literal["renew", "cancel", "review_needed", "not_applicable"]
    renewal_date: date


class BudgetInput(BaseModel):
    name: str = Field(default="All providers", min_length=1, max_length=100)
    monthly_limit: Decimal = Field(gt=0, max_digits=16, decimal_places=4)
    currency: str = Field(pattern=r"^[A-Za-z]{3}$")

