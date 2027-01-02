"""Pydantic models for API requests and responses."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


def normalize_item_number(value: str) -> str:
    """Keep digits only for reliable Costco item-number matching."""
    cleaned = "".join(ch for ch in str(value) if ch.isdigit())
    return cleaned


class ReceiptItemInput(BaseModel):
    item_number: str = Field(..., min_length=1, max_length=20)
    raw_description: str = Field(default="", max_length=240)
    clean_name: str = Field(default="", max_length=240)
    qty: float = Field(default=1.0, gt=0, le=500)
    unit_price_paid: float = Field(..., ge=0, le=100000)
    instant_savings_applied: float = Field(default=0.0, ge=0, le=100000)

    @field_validator("item_number")
    @classmethod
    def check_item_number(cls, v: str) -> str:
        digits = normalize_item_number(v)
        if len(digits) < 4 or len(digits) > 12:
            raise ValueError("Item number must contain 4 to 12 digits.")
        return digits


class ReceiptCreateRequest(BaseModel):
    receipt_number: str = Field(default="", max_length=80)
    purchase_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    warehouse_id: int | None = None
    warehouse_label: str = Field(default="", max_length=120)
    channel: Literal["warehouse", "online"] = "warehouse"
    source: str = Field(default="manual", max_length=40)
    original_filename: str = Field(default="", max_length=255)
    stored_filename: str = Field(default="", max_length=255)
    raw_text: str = Field(default="", max_length=200000)
    file_sha256: str = Field(default="", max_length=64)
    subtotal: float | None = None
    notes: str = Field(default="", max_length=1000)
    allow_duplicate: bool = False
    items: list[ReceiptItemInput] = Field(..., min_length=1)


class PasteTextRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=200000)


class DealCreateRequest(BaseModel):
    item_number: str = Field(..., min_length=1, max_length=20)
    item_name: str = Field(default="", max_length=240)
    warehouse_code: str | None = Field(default=None, max_length=20)
    source: str = Field(default="manual", max_length=40)
    promo_type: Literal["fixed_price", "amount_off"] = "amount_off"
    promo_price: float | None = Field(default=None, ge=0, le=100000)
    discount_amount: float | None = Field(default=None, gt=0, le=100000)
    promo_start: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    promo_end: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    quantity_limit: int | None = Field(default=None, ge=1, le=500)
    source_url: str = Field(default="", max_length=500)
    notes: str = Field(default="", max_length=500)

    @field_validator("item_number")
    @classmethod
    def check_item_number(cls, v: str) -> str:
        digits = normalize_item_number(v)
        if len(digits) < 4 or len(digits) > 12:
            raise ValueError("Item number must contain 4 to 12 digits.")
        return digits

    @field_validator("warehouse_code")
    @classmethod
    def clean_warehouse(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip().lstrip("#")
        return s or None


class DealImportTextRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=200000)
    source: str = Field(default="coupon_book", max_length=40)
    promo_start: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    promo_end: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    warehouse_code: str | None = Field(default=None, max_length=20)


class AdjustmentActionRequest(BaseModel):
    action: Literal["adjusted", "dismissed", "reopen"]
    actual_refund: float | None = Field(default=None, ge=0, le=100000)
    notes: str = Field(default="", max_length=500)


class WarehouseCreateRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=20)
    name: str = Field(..., min_length=1, max_length=120)
    address: str = Field(default="", max_length=240)
    is_primary: bool = False

    @field_validator("code")
    @classmethod
    def clean_code(cls, v: str) -> str:
        return v.strip().lstrip("#")


class ReceiptUpdateRequest(BaseModel):
    purchase_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    warehouse_id: int | None = None
    channel: Literal["warehouse", "online"] = "warehouse"
    receipt_number: str = Field(default="", max_length=80)
    notes: str = Field(default="", max_length=1000)


class ReceiptItemUpdateRequest(BaseModel):
    item_number: str = Field(..., min_length=1, max_length=20)
    clean_name: str = Field(default="", max_length=240)
    qty: float = Field(default=1.0, gt=0, le=500)
    unit_price_paid: float = Field(..., ge=0, le=100000)
    instant_savings_applied: float = Field(default=0.0, ge=0, le=100000)

    @field_validator("item_number")
    @classmethod
    def check_item_number(cls, v: str) -> str:
        digits = normalize_item_number(v)
        if len(digits) < 4 or len(digits) > 12:
            raise ValueError("Item number must contain 4 to 12 digits.")
        return digits


class DealUpdateRequest(BaseModel):
    item_number: str | None = Field(default=None, max_length=20)
    item_name: str = Field(default="", max_length=240)
    warehouse_code: str | None = Field(default=None, max_length=20)
    promo_type: Literal["fixed_price", "amount_off"] = "amount_off"
    promo_price: float | None = Field(default=None, ge=0, le=100000)
    discount_amount: float | None = Field(default=None, gt=0, le=100000)
    promo_start: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    promo_end: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    quantity_limit: int | None = Field(default=None, ge=1, le=500)

    @field_validator("item_number")
    @classmethod
    def check_item_number(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = str(v).strip()
        if not s:
            return None
        digits = normalize_item_number(s)
        if len(digits) < 4 or len(digits) > 12:
            raise ValueError("Item number must contain 4 to 12 digits.")
        return digits

    @field_validator("warehouse_code")
    @classmethod
    def clean_warehouse(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip().lstrip("#")
        return s or None


class SettingsUpdateRequest(BaseModel):
    adjustment_window_days: int = Field(default=30, ge=1, le=365)
    min_savings_amount: float = Field(default=0.01, ge=0.0, le=10000)
    expiring_soon_days: int = Field(default=5, ge=1, le=30)
    raw_file_retention_days: int = Field(default=45, ge=-1, le=3650)
    ntfy_url: str = Field(default="", max_length=300)
    ntfy_topic: str = Field(default="", max_length=120)
    webhook_url: str = Field(default="", max_length=500)
    send_summary_webhooks: bool = True
    enable_coupon_feed_sync: bool = True
    check_for_updates: bool = True
