"""Tests for one-click SQLite backup, inline item/deal editing, and PNG app icons."""

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_backup_db_downloads_valid_sqlite_snapshot_and_respects_auth(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path / "data",
        sync_interval_minutes=0,
        enable_coupon_feed_sync=False,
        app_password="secret-password",
    )
    with TestClient(create_app(cfg)) as client:
        # Requires auth when APP_PASSWORD is set
        unauth = client.get("/api/backup/db")
        assert unauth.status_code == 401

        auth = ("admin", "secret-password")
        r = client.post(
            "/api/receipts",
            auth=auth,
            json={
                "purchase_date": "2026-12-10",
                "channel": "warehouse",
                "items": [
                    {
                        "item_number": "1648210",
                        "clean_name": "Huggies Plus",
                        "qty": 1,
                        "unit_price_paid": 49.99,
                        "instant_savings_applied": 0.0,
                    }
                ],
            },
        )
        assert r.status_code == 200

        dl = client.get("/api/backup/db", auth=auth)
        assert dl.status_code == 200
        assert "costco-adjust-backup-" in dl.headers.get("content-disposition", "")

        snap_path = tmp_path / "downloaded.db"
        snap_path.write_bytes(dl.content)
        with sqlite3.connect(str(snap_path)) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM receipt_items").fetchone()[0]
            assert cnt == 1


def test_edit_receipt_item_and_deal_recomputes_subtotal_and_matches(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path / "data",
        sync_interval_minutes=0,
        enable_coupon_feed_sync=False,
        fixed_today="2026-12-20",
    )
    with TestClient(create_app(cfg)) as client:
        rec = client.post(
            "/api/receipts",
            json={
                "purchase_date": "2026-12-10",
                "channel": "warehouse",
                "items": [
                    {
                        "item_number": "1648210",
                        "clean_name": "Huggies Typo",
                        "qty": 1,
                        "unit_price_paid": 40.00,
                        "instant_savings_applied": 0.0,
                    }
                ],
            },
        )
        assert rec.status_code == 200
        item_id = rec.json()["receipt"]["items"][0]["id"]

        # Edit receipt item price/qty/name
        upd = client.put(
            f"/api/receipt-items/{item_id}",
            json={
                "item_number": "1648210",
                "clean_name": "Huggies Plus",
                "qty": 2,
                "unit_price_paid": 49.99,
                "instant_savings_applied": 0.0,
            },
        )
        assert upd.status_code == 200
        assert upd.json()["item"]["clean_name"] == "Huggies Plus"
        assert upd.json()["item"]["line_total"] == 99.98

        receipts = client.get("/api/receipts").json()["receipts"]
        assert receipts[0]["subtotal"] == 99.98

        # Add a deal and then edit its discount amount + limit
        deal_resp = client.post(
            "/api/deals",
            json={
                "item_number": "1648210",
                "item_name": "Huggies Plus",
                "promo_type": "amount_off",
                "discount_amount": 5.00,
                "promo_start": "2026-12-15",
                "promo_end": "2027-01-15",
            },
        )
        assert deal_resp.status_code == 200
        deal_id = deal_resp.json()["deal"]["id"]

        dupd = client.put(
            f"/api/deals/{deal_id}",
            json={
                "item_name": "Huggies Plus Diapers",
                "promo_type": "amount_off",
                "discount_amount": 10.00,
                "promo_start": "2026-12-15",
                "promo_end": "2027-01-15",
                "quantity_limit": 1,
            },
        )
        assert dupd.status_code == 200
        assert dupd.json()["deal"]["discount_amount"] == 10.00
        assert dupd.json()["deal"]["quantity_limit"] == 1

        # Eligible adjustment reflects updated $10.00 off capped at qty limit 1
        adj = client.get("/api/adjustments?status=eligible").json()["items"]
        assert any(a["item_number"] == "1648210" and a["total_savings"] == 10.00 for a in adj)


def test_png_app_icons_served_for_ios_and_pwa(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path / "data",
        sync_interval_minutes=0,
        enable_coupon_feed_sync=False,
    )
    with TestClient(create_app(cfg)) as client:
        for icon_name in ("icon-180.png", "icon-192.png", "icon-512.png"):
            resp = client.get(f"/static/{icon_name}")
            assert resp.status_code == 200
            assert resp.content.startswith(b"\x89PNG")
        manifest = client.get("/manifest.json").json()
        srcs = {ic["src"] for ic in manifest["icons"]}
        assert "/static/icon-192.png" in srcs
        assert "/static/icon-512.png" in srcs
