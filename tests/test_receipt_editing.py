"""Tests for editing saved receipt headers, adding missed items, and deleting single items."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_edit_receipt_add_and_delete_single_item(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path / "data",
        sync_interval_minutes=0,
        enable_coupon_feed_sync=False,
        fixed_today="2026-12-29",
    )
    with TestClient(create_app(cfg)) as client:
        # Save an initial receipt with a wrong date and a missed item
        rec = client.post(
            "/api/receipts",
            json={
                "purchase_date": "2026-12-27",
                "channel": "warehouse",
                "items": [
                    {
                        "item_number": "1951001",
                        "clean_name": "Sample Snack",
                        "qty": 1,
                        "unit_price_paid": 13.99,
                        "instant_savings_applied": 4.00,
                    }
                ],
            },
        )
        assert rec.status_code == 200
        rec_id = rec.json()["receipt"]["id"]

        # 1. Fix receipt date -> 2026-12-29 and verify expires_on updates (+30 days)
        upd_rec = client.put(
            f"/api/receipts/{rec_id}",
            json={
                "purchase_date": "2026-12-29",
                "channel": "warehouse",
                "warehouse_id": None,
                "receipt_number": "REC-12345",
                "notes": "Fixed date",
            },
        )
        assert upd_rec.status_code == 200
        assert upd_rec.json()["receipt"]["purchase_date"] == "2026-12-29"
        assert upd_rec.json()["receipt"]["items"][0]["expires_on"] == "2027-01-28"

        # 2. Add a missed item and confirm deal matching + subtotal recalculation
        client.post(
            "/api/deals",
            json={
                "item_number": "545001",
                "item_name": "Sample Nuts",
                "promo_type": "amount_off",
                "discount_amount": 3.00,
                "promo_start": "2026-12-21",
                "promo_end": "2027-01-18",
            },
        )
        add_resp = client.post(
            f"/api/receipts/{rec_id}/items",
            json={
                "item_number": "545001",
                "clean_name": "Sample Nuts",
                "qty": 1,
                "unit_price_paid": 16.99,
                "instant_savings_applied": 0.0,
            },
        )
        assert add_resp.status_code == 200
        added_id = add_resp.json()["item"]["id"]
        assert add_resp.json()["item"]["expires_on"] == "2027-01-28"

        listed = client.get("/api/receipts").json()["receipts"][0]
        assert listed["subtotal"] == 26.98
        assert len(listed["items"]) == 2

        adj = client.get("/api/adjustments?status=eligible").json()["items"]
        assert any(a["item_number"] == "545001" and a["total_savings"] == 3.00 for a in adj)

        # 3. Delete the single item and confirm subtotal + open adjustment clean up
        del_resp = client.delete(f"/api/receipt-items/{added_id}")
        assert del_resp.status_code == 200
        listed2 = client.get("/api/receipts").json()["receipts"][0]
        assert listed2["subtotal"] == 9.99
        assert len(listed2["items"]) == 1
        assert client.get("/api/adjustments?status=eligible").json()["items"] == []
