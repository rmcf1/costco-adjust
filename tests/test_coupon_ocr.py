"""Tests for automated Coupon Book OCR spatial parser, brand fallback, and orphan cleanup."""

import os
import time
from datetime import date
from pathlib import Path

from app.config import Settings
from app.db import get_conn, init_db
from app.models import ReceiptCreateRequest, ReceiptItemInput
from app.repositories import create_receipt, list_adjustments, upsert_keyword_observation
from app.services.coupon_ocr import (
    COUPON_OCR_PARSER_VERSION,
    OcrWord,
    _is_superscript_pixel_profile,
    extract_coupon_date_range,
    parse_coupon_page_cards,
    scan_coupon_book_post,
)
from PIL import Image, ImageDraw
from app.services.matcher import recompute_adjustments
from app.services.retention import cleanup_orphaned_uploads


def test_extract_coupon_date_range_with_periods():
    start, end = extract_coupon_date_range(
        "Savings valid Dec. 21, 2026 - Jan. 18, 2027 Costcolnsider.com",
        "2026-01-01",
        "2026-01-28",
    )
    assert start == "2026-12-21"
    assert end == "2027-01-18"


def test_spatial_card_extraction_exact_and_variable_items():
    words = [
        # Left column card: Huggies (variable item numbers)
        OcrWord("SAVE", 40, 40, 80, 35),
        OcrWord("$10", 130, 40, 70, 35),
        OcrWord("Huggies", 40, 100, 120, 30),
        OcrWord("Plus", 170, 100, 70, 30),
        OcrWord("Diapers", 40, 140, 120, 30),
        OcrWord("Item", 40, 190, 60, 24),
        OcrWord("numbers", 110, 190, 90, 24),
        OcrWord("vary.", 210, 190, 60, 24),
        # Middle column card: RICO Baby Wipes (exact item number 1692255)
        OcrWord("SAVE", 600, 40, 80, 35),
        OcrWord("$4", 690, 40, 50, 35),
        OcrWord("RICO", 600, 100, 80, 30),
        OcrWord("Baby", 690, 100, 80, 30),
        OcrWord("Wipes", 780, 100, 90, 30),
        OcrWord("Item", 600, 150, 60, 24),
        OcrWord("1692255", 670, 150, 110, 24),
    ]
    cards = parse_coupon_page_cards(
        words,
        "Savings valid Dec. 21, 2026 - Jan. 18, 2027",
        width=1800,
        height=2400,
        page_url="https://example.com/page-5.jpg",
        fallback_start="2026-12-21",
        fallback_end="2027-01-18",
    )
    assert len(cards) == 2

    huggies = next(c for c in cards if c.discount_amount == 10.0)
    assert huggies.variable_items is True
    assert huggies.item_numbers == []
    assert "huggies" in huggies.keywords

    rico = next(c for c in cards if c.discount_amount == 4.0)
    assert rico.item_numbers == ["1692255"]
    assert rico.variable_items is False


def test_keyword_brand_fallback_matches_huggies_without_noise(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path / "data", sync_interval_minutes=0)
    init_db(cfg)
    today = date(2026, 12, 21)
    now = "2026-12-21T14:00:00-07:00"

    with get_conn(cfg.db_path) as conn:
        create_receipt(
            conn,
            ReceiptCreateRequest(
                purchase_date="2026-11-25",
                warehouse_id=1,
                items=[
                    ReceiptItemInput(item_number="782796", clean_name="Kswtr40Pk", qty=3, unit_price_paid=3.99),
                    ReceiptItemInput(item_number="2084516", clean_name="Fruit Tray", qty=1, unit_price_paid=24.99),
                    ReceiptItemInput(item_number="1648210", clean_name="Huggies Sz5", qty=1, unit_price_paid=49.99),
                ],
            ),
            window_days=30,
            retention_days=45,
            today=today,
            now_iso=now,
        )
        upsert_keyword_observation(
            conn,
            item_name="Huggies Plus Diapers",
            keywords=["huggies", "diapers"],
            discount_amount=10.00,
            promo_start="2026-12-21",
            promo_end="2027-01-18",
            source="coupon_book",
            source_url="https://example.com/page-5.jpg",
            notes="Auto-extracted",
            now_iso=now,
        )
        recompute_adjustments(conn, today, 0.01, now)
        eligible = list_adjustments(conn, ["eligible"], today)
        assert len(eligible) == 1
        assert eligible[0]["item_number"] == "1648210"
        assert eligible[0]["total_savings"] == 10.00
        assert eligible[0]["match_type"] == "keyword"


def test_orphan_upload_cleanup(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path / "data", sync_interval_minutes=0)
    init_db(cfg)
    orphan = cfg.uploads_dir / "abandoned.jpg"
    orphan.write_bytes(b"old")
    old_ts = time.time() - (48 * 3600)
    os.utime(orphan, (old_ts, old_ts))

    fresh = cfg.uploads_dir / "fresh_preview.jpg"
    fresh.write_bytes(b"new")

    with get_conn(cfg.db_path) as conn:
        removed = cleanup_orphaned_uploads(conn, cfg.uploads_dir, max_age_hours=24)
        assert removed == 1
        assert not orphan.exists()
        assert fresh.exists()


def _make_badge_image(superscript: bool) -> Image.Image:
    """Create a synthetic grayscale badge crop of '$450' (superscript vs full-height)."""
    img = Image.new("L", (140, 60), color=255)
    draw = ImageDraw.Draw(img)
    # '$' and '4' at full height (y: 8..50)
    draw.rectangle([10, 8, 22, 50], fill=20)
    draw.rectangle([34, 8, 54, 50], fill=20)
    if superscript:
        # Trailing '5' and '0' shorter and raised near top (y: 8..30)
        draw.rectangle([68, 8, 88, 30], fill=20)
        draw.rectangle([100, 8, 120, 30], fill=20)
    else:
        # Trailing '5' and '0' full height down to baseline (y: 8..50)
        draw.rectangle([68, 8, 88, 50], fill=20)
        draw.rectangle([100, 8, 120, 50], fill=20)
    return img


def test_superscript_pixel_profile_distinguishes_superscript_vs_full_height():
    word = OcrWord("$450", 2, 2, 136, 56)
    assert _is_superscript_pixel_profile(_make_badge_image(superscript=True), word) is True
    assert _is_superscript_pixel_profile(_make_badge_image(superscript=False), word) is False


def test_superscript_tier_priority_and_cross_checks():
    # Tier 1: Instant Savings cross-check fixes merged $420 -> $4.20
    words_tier1 = [
        OcrWord("SAVE", 40, 40, 80, 35),
        OcrWord("$420", 130, 40, 90, 35),
        OcrWord("Lobster", 40, 100, 100, 30),
        OcrWord("Ravioli", 150, 100, 100, 30),
        OcrWord("Item", 40, 150, 60, 24),
        OcrWord("1785461", 110, 150, 110, 24),
        OcrWord("Warehouse", 40, 210, 110, 24),
        OcrWord("Price", 160, 210, 60, 24),
        OcrWord("$13.99", 230, 210, 80, 24),
        OcrWord("Instant", 40, 245, 90, 24),
        OcrWord("Savings", 140, 245, 90, 24),
        OcrWord("-4.20", 240, 245, 70, 24),
    ]
    cards1 = parse_coupon_page_cards(
        words_tier1, "", 1800, 2400, "https://example.com/p1.jpg", "2026-11-16", "2026-12-20"
    )
    assert len(cards1) == 1
    assert cards1[0].discount_amount == 4.20

    # Tier 2: Split-token TSV bounding boxes ($4 + smaller raised 50 -> $4.50)
    words_tier2 = [
        OcrWord("SAVE", 40, 40, 80, 44),
        OcrWord("$4", 130, 40, 48, 44),
        OcrWord("50", 182, 42, 34, 24),
        OcrWord("Folgers", 40, 105, 100, 30),
        OcrWord("Item", 40, 150, 60, 24),
        OcrWord("1660437", 110, 150, 110, 24),
    ]
    cards2 = parse_coupon_page_cards(
        words_tier2, "", 1800, 2400, "https://example.com/p2.jpg", "2026-11-16", "2026-12-20"
    )
    assert len(cards2) == 1
    assert cards2[0].discount_amount == 4.50

    # Tier 3: Merged single-token pixel height profile keeps real full-height $250 whole
    full_height_img = _make_badge_image(superscript=False)
    words_tier3_full = [
        OcrWord("SAVE", 10, 4, 40, 40),
        OcrWord("$250", 2, 2, 136, 56),
        OcrWord("Sectional", 10, 90, 120, 30),
        OcrWord("Item", 10, 140, 60, 24),
        OcrWord("1999999", 80, 140, 110, 24),
    ]
    cards3_full = parse_coupon_page_cards(
        words_tier3_full,
        "",
        1800,
        2400,
        "https://example.com/p3.jpg",
        "2026-11-16",
        "2026-12-20",
        preprocessed_image=full_height_img,
    )
    assert len(cards3_full) == 1
    assert cards3_full[0].discount_amount == 250.0

    # Tier 4: Text-only fallback converts $550 -> $5.50 while preserving $200 -> $200.00
    words_tier4 = [
        OcrWord("SAVE", 40, 40, 80, 35),
        OcrWord("$550", 130, 40, 90, 35),
        OcrWord("Olipop", 40, 100, 100, 30),
        OcrWord("Item", 40, 150, 60, 24),
        OcrWord("2041444", 110, 150, 110, 24),
        OcrWord("SAVE", 650, 40, 80, 35),
        OcrWord("$200", 740, 40, 90, 35),
        OcrWord("Television", 650, 100, 120, 30),
        OcrWord("Item", 650, 150, 60, 24),
        OcrWord("3000123", 720, 150, 110, 24),
    ]
    cards4 = parse_coupon_page_cards(
        words_tier4, "", 1800, 2400, "https://example.com/p4.jpg", "2026-12-21", "2027-01-18"
    )
    by_item = {c.item_numbers[0]: c.discount_amount for c in cards4}
    assert by_item["2041444"] == 5.50
    assert by_item["3000123"] == 200.0


def test_auto_rescan_stale_parser_version_and_sibling_date_reuse(tmp_path: Path, monkeypatch):
    cfg = Settings(data_dir=tmp_path / "data", sync_interval_minutes=0)
    init_db(cfg)
    post_url = "https://www.costcoinsider.com/costco-november-2026-coupon-book/"
    page1 = "https://www.costcoinsider.com/wp-content/uploads/2026/11/costco-november-2026-coupon-book-1.jpg"
    page2 = "https://www.costcoinsider.com/wp-content/uploads/2026/11/costco-november-2026-coupon-book-2.jpg"
    now = "2026-12-26T06:00:00-07:00"

    post_html = f'<img src="{page1}"><img src="{page2}">'

    class _FakeResp:
        def __init__(self, status_code=200, text="", content=b"img"):
            self.status_code = status_code
            self.text = text
            self.content = content

        def raise_for_status(self):
            pass

    def _fake_get(url, **kwargs):
        if url == post_url:
            return _FakeResp(text=post_html)
        return _FakeResp(content=b"fake-img")

    def _fake_ocr(image_bytes: bytes):
        # Toggle between page1 (no footer) and page2 (has Nov. 16 - Dec. 20 footer)
        _fake_ocr.calls += 1
        if _fake_ocr.calls == 1:
            return (
                [
                    OcrWord("SAVE", 40, 40, 80, 35),
                    OcrWord("$450", 130, 40, 90, 35),
                    OcrWord("Folgers", 40, 100, 100, 30),
                    OcrWord("Item", 40, 150, 60, 24),
                    OcrWord("1660437", 110, 150, 110, 24),
                ],
                "SAVE $450 Folgers Item 1660437",
                1800,
                2400,
                None,
            )
        return (
            [
                OcrWord("SAVE", 40, 40, 80, 35),
                OcrWord("$4", 130, 40, 50, 35),
                OcrWord("Senoble", 40, 100, 100, 30),
                OcrWord("Item", 40, 150, 60, 24),
                OcrWord("1920744", 110, 150, 110, 24),
            ],
            "SAVE $4 Senoble Item 1920744 Savings valid Nov. 16 - Dec. 20, 2026 Nov. 16, 2026 - Dec. 20, 2026",
            1800,
            2400,
            None,
        )

    _fake_ocr.calls = 0

    monkeypatch.setattr("app.services.coupon_ocr.shutil.which", lambda _: "/usr/bin/tesseract")
    monkeypatch.setattr("app.services.coupon_ocr.httpx.get", _fake_get)
    monkeypatch.setattr("app.services.coupon_ocr._ocr_image_with_canvas", _fake_ocr)
    monkeypatch.setattr("app.services.coupon_ocr.time.sleep", lambda _: None)

    with get_conn(cfg.db_path) as conn:
        # Seed a stale parser_version=1 cached page and a bogus $450 OCR observation
        conn.execute(
            """
            INSERT INTO coupon_pages (
                post_url, post_title, page_url, promo_start, promo_end,
                source, ocr_text, deals_extracted, parser_version, scanned_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (post_url, "Nov Coupon Book", page1, "2026-12-23", "2027-01-20", "coupon_book", "old", 1, now),
        )
        conn.execute(
            """
            INSERT INTO price_observations (
                item_number, item_name, source, promo_type, discount_amount,
                promo_start, promo_end, source_url, notes, dedup_key, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "1660437",
                "Folgers",
                "coupon_book",
                "amount_off",
                450.0,
                "2026-12-23",
                "2027-01-20",
                page1,
                "Auto-extracted via Coupon Book OCR",
                "stale-key-1",
                now,
            ),
        )
        conn.commit()

        cards, scanned, skipped = scan_coupon_book_post(
            conn=conn,
            post_url=post_url,
            post_title="Nov Coupon Book",
            source="coupon_book",
            fallback_start="2026-12-23",
            fallback_end="2027-01-20",
            today=date(2026, 12, 26),
            now_iso=now,
        )

        assert scanned == 2
        assert skipped == 0
        # Stale $450 OCR observation was deleted
        old_row = conn.execute(
            "SELECT * FROM price_observations WHERE dedup_key = 'stale-key-1'"
        ).fetchone()
        assert old_row is None

        # Page 1 reused Page 2's Nov 16 - Dec 20 footer date range and fixed $450 -> $4.50
        folgers = next(c for c in cards if c.item_numbers == ["1660437"])
        assert folgers.discount_amount == 4.50
        assert folgers.promo_start == "2026-11-16"
        assert folgers.promo_end == "2026-12-20"

        versions = {
            r["page_url"]: r["parser_version"]
            for r in conn.execute("SELECT page_url, parser_version FROM coupon_pages").fetchall()
        }
        assert versions[page1] == COUPON_OCR_PARSER_VERSION
        assert versions[page2] == COUPON_OCR_PARSER_VERSION
