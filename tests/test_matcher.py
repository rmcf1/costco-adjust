"""Tests for exact item-number matching engine and 30-day window logic."""

from datetime import date
from pathlib import Path

from app.config import Settings
from app.db import get_conn, init_db
from app.models import DealCreateRequest, ReceiptCreateRequest, ReceiptItemInput
from app.repositories import (
    create_receipt,
    list_adjustments,
    update_adjustment_status,
    upsert_price_observation,
)
from app.services.matcher import recompute_adjustments


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", sync_interval_minutes=0)


def test_amount_off_fixed_price_and_stacking(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    init_db(cfg)
    today = date(2026, 12, 21)
    now = "2026-12-21T12:00:00-07:00"

    with get_conn(cfg.db_path) as conn:
        # Bought Huggies full price (11/25 -> expires 12/25, 4 days left!)
        # Bought Charmin already with $6 instant savings
        # Bought Paper Towels qty 2 at $22.99
        create_receipt(
            conn,
            ReceiptCreateRequest(
                purchase_date="2026-11-25",
                warehouse_id=1,
                items=[
                    ReceiptItemInput(item_number="1648210", clean_name="Huggies Plus", qty=1, unit_price_paid=49.99),
                    ReceiptItemInput(item_number="1290411", clean_name="Charmin", qty=1, unit_price_paid=29.99, instant_savings_applied=6.00),
                    ReceiptItemInput(item_number="1884210", clean_name="Paper Towels", qty=2, unit_price_paid=22.99),
                ],
            ),
            window_days=30,
            retention_days=45,
            today=today,
            now_iso=now,
        )

        # Coupon book: Huggies $10 off (eligible today!), Charmin $6 off (NO incremental savings),
        # Charmin $8 off (incremental $2 savings!), Paper Towels fixed $19.99 (2 * $3 = $6!)
        for deal in [
            DealCreateRequest(item_number="1648210", promo_type="amount_off", discount_amount=10.00, promo_start="2026-12-21", promo_end="2027-01-18"),
            DealCreateRequest(item_number="1290411", promo_type="amount_off", discount_amount=6.00, promo_start="2026-12-21", promo_end="2027-01-18"),
            DealCreateRequest(item_number="1290411", promo_type="amount_off", discount_amount=8.00, promo_start="2026-12-21", promo_end="2027-01-18"),
            DealCreateRequest(item_number="1884210", promo_type="fixed_price", promo_price=19.99, promo_start="2026-12-21", promo_end="2027-01-18"),
        ]:
            upsert_price_observation(conn, deal, now)

        recompute_adjustments(conn, today, min_savings_amount=0.01, now_iso=now)
        eligible = list_adjustments(conn, ["eligible"], today)
        by_item = {i["item_number"]: i for i in eligible}

        assert len(eligible) == 3
        assert by_item["1648210"]["total_savings"] == 10.00
        assert by_item["1648210"]["estimated_sale_price"] == 39.99
        assert by_item["1648210"]["days_left"] == 4
        assert by_item["1290411"]["total_savings"] == 2.00
        assert by_item["1884210"]["total_savings"] == 6.00

        # Marking adjusted persists even after recompute
        update_adjustment_status(conn, by_item["1648210"]["id"], "adjusted", 10.00, "", now, today)
        recompute_adjustments(conn, today, min_savings_amount=0.01, now_iso=now)
        assert len(list_adjustments(conn, ["eligible"], today)) == 2
        assert len(list_adjustments(conn, ["adjusted"], today, dedupe_best_per_item=False)) == 1


def test_upcoming_warehouse_scoping_and_expiration(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    init_db(cfg)
    today = date(2026, 12, 21)
    now = "2026-12-21T12:00:00-07:00"

    with get_conn(cfg.db_path) as conn:
        create_receipt(
            conn,
            ReceiptCreateRequest(
                purchase_date="2026-12-10",
                warehouse_id=1,  # #1001 Main Warehouse
                items=[
                    ReceiptItemInput(item_number="5551234", clean_name="Test Item", qty=1, unit_price_paid=20.00),
                ],
            ),
            window_days=30,
            retention_days=45,
            today=today,
            now_iso=now,
        )
        # Deal at #1002 only -> must NOT match #1001 receipt
        upsert_price_observation(
            conn,
            DealCreateRequest(
                item_number="5551234",
                warehouse_code="1002",
                promo_type="fixed_price",
                promo_price=15.00,
                promo_start="2026-12-21",
                promo_end="2027-01-10",
            ),
            now,
        )
        # Deal starting in 4 days (still inside 30-day window ending Jan 9!) -> upcoming!
        upsert_price_observation(
            conn,
            DealCreateRequest(
                item_number="5551234",
                promo_type="amount_off",
                discount_amount=0.50,  # tiny saving — must STILL alert ("a saving is a saving")
                promo_start="2026-12-25",
                promo_end="2027-01-10",
            ),
            now,
        )
        recompute_adjustments(conn, today, min_savings_amount=0.01, now_iso=now)
        assert list_adjustments(conn, ["eligible"], today) == []
        upcoming = list_adjustments(conn, ["upcoming"], today)
        assert len(upcoming) == 1
        assert upcoming[0]["total_savings"] == 0.50
        assert upcoming[0]["days_until_promo"] == 4

        # Fast-forward past expiration (Jan 15) -> expired!
        recompute_adjustments(conn, date(2027, 1, 15), min_savings_amount=0.01, now_iso=now)
        assert list_adjustments(conn, ["upcoming"], date(2027, 1, 15)) == []
        assert len(list_adjustments(conn, ["expired"], date(2027, 1, 15), False)) == 1


def test_amount_off_cannot_exceed_item_price(tmp_path: Path):
    cfg = _make_settings(tmp_path)
    init_db(cfg)
    today = date(2026, 12, 26)
    now = "2026-12-26T06:00:00-07:00"

    with get_conn(cfg.db_path) as conn:
        create_receipt(
            conn,
            ReceiptCreateRequest(
                purchase_date="2026-12-05",
                warehouse_id=1,
                items=[
                    ReceiptItemInput(
                        item_number="1660437",
                        clean_name="Folgers 43.5",
                        qty=1,
                        unit_price_paid=13.99,
                    ),
                ],
            ),
            window_days=30,
            retention_days=45,
            today=today,
            now_iso=now,
        )
        upsert_price_observation(
            conn,
            DealCreateRequest(
                item_number="1660437",
                promo_type="amount_off",
                discount_amount=450.00,
                promo_start="2026-12-21",
                promo_end="2027-01-18",
            ),
            now,
        )
        upsert_price_observation(
            conn,
            DealCreateRequest(
                item_number="1660437",
                promo_type="amount_off",
                discount_amount=4.50,
                promo_start="2026-12-21",
                promo_end="2027-01-18",
            ),
            now,
        )
        recompute_adjustments(conn, today, min_savings_amount=0.01, now_iso=now)
        eligible = list_adjustments(conn, ["eligible"], today)
        assert len(eligible) == 1
        assert eligible[0]["discount_amount"] == 4.50
        assert eligible[0]["total_savings"] == 4.50
