"""SQLite schema initialization and connection helpers."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config import Settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS warehouses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    is_primary INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_number TEXT NOT NULL DEFAULT '',
    purchase_date TEXT NOT NULL,
    warehouse_id INTEGER REFERENCES warehouses(id) ON DELETE SET NULL,
    warehouse_label TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT 'warehouse' CHECK (channel IN ('warehouse', 'online')),
    source TEXT NOT NULL DEFAULT 'manual',
    original_filename TEXT NOT NULL DEFAULT '',
    stored_filename TEXT NOT NULL DEFAULT '',
    raw_text TEXT NOT NULL DEFAULT '',
    raw_file_expires_at TEXT,
    subtotal REAL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS receipt_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id) ON DELETE CASCADE,
    item_number TEXT NOT NULL,
    raw_description TEXT NOT NULL DEFAULT '',
    clean_name TEXT NOT NULL DEFAULT '',
    qty REAL NOT NULL DEFAULT 1,
    unit_price_paid REAL NOT NULL,
    instant_savings_applied REAL NOT NULL DEFAULT 0,
    net_unit_price REAL NOT NULL,
    line_total REAL NOT NULL,
    expires_on TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_receipt_items_item_number ON receipt_items(item_number);
CREATE INDEX IF NOT EXISTS idx_receipt_items_expires_on ON receipt_items(expires_on);
CREATE INDEX IF NOT EXISTS idx_receipt_items_receipt_id ON receipt_items(receipt_id);

CREATE TABLE IF NOT EXISTS price_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_number TEXT NOT NULL,
    item_name TEXT NOT NULL DEFAULT '',
    warehouse_code TEXT,
    source TEXT NOT NULL,
    promo_type TEXT NOT NULL CHECK (promo_type IN ('fixed_price', 'amount_off')),
    promo_price REAL,
    discount_amount REAL,
    promo_start TEXT NOT NULL,
    promo_end TEXT,
    source_url TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    dedup_key TEXT NOT NULL UNIQUE,
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_price_obs_item_number ON price_observations(item_number);
CREATE INDEX IF NOT EXISTS idx_price_obs_dates ON price_observations(promo_start, promo_end);

CREATE TABLE IF NOT EXISTS adjustments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_item_id INTEGER NOT NULL REFERENCES receipt_items(id) ON DELETE CASCADE,
    observation_id INTEGER NOT NULL REFERENCES price_observations(id) ON DELETE CASCADE,
    savings_per_unit REAL NOT NULL,
    total_savings REAL NOT NULL,
    estimated_sale_price REAL,
    status TEXT NOT NULL CHECK (status IN ('eligible', 'upcoming', 'adjusted', 'dismissed', 'expired')),
    notified_eligible_at TEXT,
    notified_expiring_at TEXT,
    adjusted_at TEXT,
    actual_refund REAL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(receipt_item_id, observation_id)
);

CREATE INDEX IF NOT EXISTS idx_adjustments_status ON adjustments(status);
CREATE INDEX IF NOT EXISTS idx_adjustments_receipt_item ON adjustments(receipt_item_id);

CREATE TABLE IF NOT EXISTS source_health (
    source_name TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    tier TEXT NOT NULL DEFAULT 'core',
    status TEXT NOT NULL DEFAULT 'idle',
    last_run_at TEXT,
    last_ok_at TEXT,
    last_message TEXT NOT NULL DEFAULT '',
    items_found INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS notification_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    target TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS coupon_pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_url TEXT NOT NULL,
    post_title TEXT NOT NULL DEFAULT '',
    page_url TEXT NOT NULL UNIQUE,
    promo_start TEXT NOT NULL,
    promo_end TEXT,
    source TEXT NOT NULL DEFAULT 'coupon_book',
    ocr_text TEXT NOT NULL DEFAULT '',
    deals_extracted INTEGER NOT NULL DEFAULT 0,
    parser_version INTEGER NOT NULL DEFAULT 1,
    scanned_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_coupon_pages_post ON coupon_pages(post_url);
CREATE INDEX IF NOT EXISTS idx_coupon_pages_dates ON coupon_pages(promo_start, promo_end);

CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

DEFAULT_WAREHOUSES = [
    ("1001", "My Home Warehouse", "Edit in Settings → My Warehouses", 1),
]


def init_db(settings: Settings) -> Path:
    """Create directories, SQLite schema, default warehouses, and seed health rows."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(settings.db_path), timeout=30)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.executescript(SCHEMA_SQL)

        # Safe incremental column migrations for existing databases
        receipt_cols = {r[1] for r in conn.execute("PRAGMA table_info(receipts)").fetchall()}
        if "file_sha256" not in receipt_cols:
            conn.execute("ALTER TABLE receipts ADD COLUMN file_sha256 TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_receipts_file_sha256 ON receipts(file_sha256)")

        obs_cols = {r[1] for r in conn.execute("PRAGMA table_info(price_observations)").fetchall()}
        if "match_keywords" not in obs_cols:
            conn.execute("ALTER TABLE price_observations ADD COLUMN match_keywords TEXT NOT NULL DEFAULT ''")
        if "match_mode" not in obs_cols:
            conn.execute("ALTER TABLE price_observations ADD COLUMN match_mode TEXT NOT NULL DEFAULT 'exact'")
        if "quantity_limit" not in obs_cols:
            conn.execute("ALTER TABLE price_observations ADD COLUMN quantity_limit INTEGER")

        adj_cols = {r[1] for r in conn.execute("PRAGMA table_info(adjustments)").fetchall()}
        if "match_type" not in adj_cols:
            conn.execute("ALTER TABLE adjustments ADD COLUMN match_type TEXT NOT NULL DEFAULT 'exact'")

        cp_cols = {r[1] for r in conn.execute("PRAGMA table_info(coupon_pages)").fetchall()}
        if "parser_version" not in cp_cols:
            conn.execute("ALTER TABLE coupon_pages ADD COLUMN parser_version INTEGER NOT NULL DEFAULT 1")

        now = settings.now_iso()
        conn.execute(
            """
            INSERT INTO schema_meta (key, value, updated_at)
            VALUES ('schema_version', '3', ?)
            ON CONFLICT(key) DO UPDATE SET value='3', updated_at=excluded.updated_at
            """,
            (now,),
        )
        existing_wh = conn.execute("SELECT COUNT(*) FROM warehouses").fetchone()[0]
        if existing_wh == 0:
            for code, name, address, is_primary in DEFAULT_WAREHOUSES:
                conn.execute(
                    """
                    INSERT INTO warehouses (code, name, address, is_primary, is_active, created_at)
                    VALUES (?, ?, ?, ?, 1, ?)
                    """,
                    (code, name, address, is_primary, now),
                )

        default_health = [
            ("manual_deals", "Manual / Import Deals (Coupon Book & Hot Buys)", "tier1", "ok", "Ready for CSV, JSON, or pasted deals"),
            ("coupon_feed", "Costco Insider RSS / Coupon Book Feed", "tier1", "idle" if settings.enable_coupon_feed_sync else "disabled", "Scheduled feed sync" if settings.enable_coupon_feed_sync else "Disabled in settings"),
            ("warehouse_probe", "Local Warehouse Inventory Check (Experimental)", "tier2", "experimental", "Optional connector — use Quick Copy item # for Costco app verification"),
        ]
        for source_name, display_name, tier, status, message in default_health:
            conn.execute(
                """
                INSERT OR IGNORE INTO source_health
                    (source_name, display_name, tier, status, last_message, items_found)
                VALUES (?, ?, ?, ?, ?, 0)
                """,
                (source_name, display_name, tier, status, message),
            )

        default_prefs = {
            "adjustment_window_days": str(settings.adjustment_window_days),
            "min_savings_amount": f"{settings.min_savings_amount:.2f}",
            "expiring_soon_days": str(settings.expiring_soon_days),
            "raw_file_retention_days": str(settings.raw_file_retention_days),
            "ntfy_url": settings.ntfy_url,
            "ntfy_topic": settings.ntfy_topic,
            "webhook_url": settings.webhook_url,
            "send_summary_webhooks": "true" if settings.send_summary_webhooks else "false",
            "enable_coupon_feed_sync": "true" if settings.enable_coupon_feed_sync else "false",
            "check_for_updates": "true" if settings.check_for_updates else "false",
        }
        for key, value in default_prefs.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                """,
                (key, value, now),
            )

        conn.commit()
    finally:
        conn.close()

    return settings.db_path


@contextmanager
def get_conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Yield a WAL-mode SQLite connection with foreign keys enabled."""
    conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
