"""Tests for v0.3.9 features: PDF extraction order, deal item_number edit, webhook toggle, analytics, and claim hints."""

from __future__ import annotations

import subprocess
from datetime import date
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import get_conn, init_db
from app.main import create_app
from app.repositories import get_spending_analytics, save_prefs
from app.services.notifications import push_summary_webhook
from app.services.parser import extract_text_from_pdf


def test_extract_text_from_pdf_prefers_pdftotext_layout(tmp_path: Path):
    pdf_path = tmp_path / "receipt.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 dummy")
    fake_proc = subprocess.CompletedProcess(
        args=["pdftotext", "-layout", str(pdf_path), "-"],
        returncode=0,
        stdout="COSTCO WHOLESALE\n1648210  HUGGIES PLUS   49.99 N\nSUBTOTAL 49.99\n",
        stderr="",
    )

    with (
        patch("app.services.parser.shutil.which", side_effect=lambda b: f"/usr/bin/{b}" if b == "pdftotext" else None),
        patch("app.services.parser.subprocess.run", return_value=fake_proc) as mock_run,
        patch("app.services.parser.PdfReader") as mock_reader,
    ):
        text, warnings = extract_text_from_pdf(pdf_path)

    assert "1648210  HUGGIES PLUS   49.99 N" in text
    assert warnings == []
    mock_run.assert_called_once()
    args = mock_run.call_args[0][0]
    assert args[:2] == ["pdftotext", "-layout"]
    mock_reader.assert_not_called()


def test_extract_text_from_pdf_falls_back_to_pdftoppm_ocr(tmp_path: Path):
    pdf_path = tmp_path / "scanned.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 image-only")

    def fake_run(cmd, **_kwargs):
        if cmd[0] == "pdftotext":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[0] == "pdftoppm":
            out_prefix = Path(cmd[-1])
            out_prefix.parent.joinpath(f"{out_prefix.name}-1.png").write_bytes(b"png")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    class _EmptyPage:
        def extract_text(self):
            return ""

    class _EmptyReader:
        def __init__(self, _path: str):
            self.pages = [_EmptyPage()]

    with (
        patch("app.services.parser.shutil.which", side_effect=lambda b: f"/usr/bin/{b}"),
        patch("app.services.parser.subprocess.run", side_effect=fake_run),
        patch("app.services.parser.PdfReader", _EmptyReader),
        patch(
            "app.services.parser.extract_text_from_image",
            return_value=("COSTCO WHOLESALE\n1884210  PAPER TOWELS  22.99 N\n", []),
        ) as mock_ocr,
    ):
        text, warnings = extract_text_from_pdf(pdf_path)

    assert "1884210  PAPER TOWELS  22.99 N" in text
    assert warnings == []
    mock_ocr.assert_called_once()


def test_edit_deal_item_number_fixes_typo_and_protects_keyword_deals(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path / "data",
        sync_interval_minutes=0,
        enable_coupon_feed_sync=False,
        fixed_today="2027-01-01",
    )
    with TestClient(create_app(cfg)) as client:
        rec = client.post(
            "/api/receipts",
            json={
                "purchase_date": "2026-12-20",
                "channel": "warehouse",
                "items": [
                    {
                        "item_number": "1723203",
                        "clean_name": "Novaform Queen Mattress",
                        "qty": 1,
                        "unit_price_paid": 519.99,
                        "instant_savings_applied": 0.0,
                    }
                ],
            },
        )
        assert rec.status_code == 200

        deal = client.post(
            "/api/deals",
            json={
                "item_number": "1722303",
                "item_name": "Novaform Queen Mattress",
                "promo_type": "amount_off",
                "discount_amount": 100.00,
                "promo_start": "2026-12-24",
                "promo_end": "2027-01-19",
            },
        )
        assert deal.status_code == 200
        deal_id = deal.json()["deal"]["id"]
        assert client.get("/api/adjustments?status=eligible").json()["items"] == []

        # Fix preview-scan typo 1722303 -> 1723203
        upd = client.put(
            f"/api/deals/{deal_id}",
            json={
                "item_number": "1723203",
                "item_name": "Novaform Queen Mattress",
                "promo_type": "amount_off",
                "discount_amount": 100.00,
                "promo_start": "2026-12-24",
                "promo_end": "2027-01-19",
            },
        )
        assert upd.status_code == 200
        assert upd.json()["deal"]["item_number"] == "1723203"
        adj = client.get("/api/adjustments?status=eligible").json()["items"]
        assert len(adj) == 1
        assert adj[0]["total_savings"] == 100.00

        # Invalid item_number rejected
        bad = client.put(
            f"/api/deals/{deal_id}",
            json={
                "item_number": "12",
                "item_name": "Novaform Queen Mattress",
                "promo_type": "amount_off",
                "discount_amount": 100.00,
                "promo_start": "2026-12-24",
                "promo_end": "2027-01-19",
            },
        )
        assert bad.status_code == 422

        # Keyword VAR deal keeps item_number == 'VAR' even if caller passes digits
        with get_conn(cfg.db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO price_observations (
                    item_number, item_name, source, promo_type, discount_amount,
                    promo_start, promo_end, dedup_key, fetched_at, match_mode, match_keywords
                ) VALUES ('VAR', 'Huggies Plus', 'coupon_book', 'amount_off', 10.0,
                          '2026-12-24', '2027-01-19', 'kw-test-key', '2027-01-01T00:00:00', 'keyword', 'huggies')
                """
            )
            kw_id = cur.lastrowid
        kw_upd = client.put(
            f"/api/deals/{kw_id}",
            json={
                "item_number": "9999999",
                "item_name": "Huggies Plus Diapers",
                "promo_type": "amount_off",
                "discount_amount": 10.00,
                "promo_start": "2026-12-24",
                "promo_end": "2027-01-19",
            },
        )
        assert kw_upd.status_code == 200
        assert kw_upd.json()["deal"]["item_number"] == "VAR"


def test_send_summary_webhooks_toggle_suppresses_silent_post(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path / "data",
        sync_interval_minutes=0,
        enable_coupon_feed_sync=False,
        webhook_url="http://127.0.0.1:9/api/webhook/costco_adjust",
    )
    init_db(cfg)
    with get_conn(cfg.db_path) as conn:
        with patch("app.services.notifications.httpx.post") as mock_post:
            mock_post.return_value.raise_for_status = lambda: None
            assert push_summary_webhook(conn, cfg) is True
            mock_post.assert_called_once()

        save_prefs(conn, {"send_summary_webhooks": False}, "2027-01-01T00:00:00")
        with patch("app.services.notifications.httpx.post") as mock_post:
            assert push_summary_webhook(conn, cfg) is False
            mock_post.assert_not_called()


def test_history_analytics_and_claim_hints_and_multi_upload_ui(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path / "data",
        sync_interval_minutes=0,
        enable_coupon_feed_sync=False,
        fixed_today="2027-01-01",
    )
    with TestClient(create_app(cfg)) as client:
        # Warehouse receipt inside 30d + instant savings
        r1 = client.post(
            "/api/receipts",
            json={
                "purchase_date": "2026-12-20",
                "channel": "warehouse",
                "items": [
                    {
                        "item_number": "1648210",
                        "clean_name": "Huggies Plus",
                        "qty": 2,
                        "unit_price_paid": 50.00,
                        "instant_savings_applied": 5.00,
                    }
                ],
            },
        )
        assert r1.status_code == 200
        # Online receipt older than 30d but inside 90d
        r2 = client.post(
            "/api/receipts",
            json={
                "purchase_date": "2026-12-05",
                "channel": "online",
                "items": [
                    {
                        "item_number": "1884210",
                        "clean_name": "KS Paper Towels",
                        "qty": 1,
                        "unit_price_paid": 25.00,
                        "instant_savings_applied": 0.0,
                    }
                ],
            },
        )
        assert r2.status_code == 200

        # Add matching deals for both channels
        client.post(
            "/api/deals",
            json={
                "item_number": "1648210",
                "item_name": "Huggies Plus",
                "promo_type": "amount_off",
                "discount_amount": 10.00,
                "promo_start": "2026-12-25",
                "promo_end": "2027-01-15",
            },
        )
        client.post(
            "/api/deals",
            json={
                "item_number": "1884210",
                "item_name": "KS Paper Towels",
                "promo_type": "amount_off",
                "discount_amount": 5.00,
                "promo_start": "2026-12-25",
                "promo_end": "2027-01-15",
            },
        )

        # Home page shows contextual warehouse and online claim hints
        home = client.get("/")
        assert home.status_code == 200
        assert "Membership / Returns desk" in home.text
        assert "Costco.com Orders &amp; Purchases" in home.text

        # Mark warehouse item adjusted ($20 refund across qty 2)
        adj_items = client.get("/api/adjustments?status=eligible").json()["items"]
        wh_adj = next(a for a in adj_items if a["item_number"] == "1648210")
        act = client.post(
            f"/api/adjustments/{wh_adj['id']}/action",
            json={"action": "adjusted", "actual_refund": 20.00, "notes": ""},
        )
        assert act.status_code == 200

        with get_conn(cfg.db_path) as conn:
            analytics = get_spending_analytics(conn, date(2027, 1, 1))
        assert analytics["spend_30d"] == 115.00  # 2*45 + 25
        assert analytics["spend_90d"] == 115.00
        assert analytics["total_tpd"] == 10.00
        assert analytics["total_claimed"] == 20.00
        assert analytics["total_saved"] == 30.00
        assert analytics["savings_rate_pct"] == 24.0  # 30 / (115 + 10)
        assert len(analytics["monthly"]) == 6
        assert analytics["top_saved"][0]["item_number"] == "1648210"
        assert analytics["top_saved"][0]["saved"] == 20.00

        hist = client.get("/history")
        assert hist.status_code == 200
        assert "Spending &amp; Savings Overview" in hist.text
        assert "24.0%" in hist.text
        assert "Top Claimed Items" in hist.text

        # Receipts page enables multi-file upload queue UI and Settings shows webhook toggle
        rec_page = client.get("/receipts")
        assert rec_page.status_code == 200
        assert "multiple" in rec_page.text
        assert "review-queue-bar" in rec_page.text
        assert "Skip &amp; Next" in rec_page.text

        settings_page = client.get("/settings")
        assert settings_page.status_code == 200
        assert "set-summary-webhooks" in settings_page.text

        deals_page = client.get("/deals")
        assert deals_page.status_code == 200
        assert "edit-deal-item-number" in deals_page.text
