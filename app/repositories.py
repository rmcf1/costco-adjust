"""Data access layer (parameterized SQLite queries)."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import date, timedelta
from typing import Any

from app.config import Settings
from app.models import (
    DealCreateRequest,
    ReceiptCreateRequest,
    WarehouseCreateRequest,
    normalize_item_number,
)


def _dict_rows(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


def get_prefs(conn: sqlite3.Connection, settings: Settings) -> dict[str, Any]:
    rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    raw = {r["key"]: r["value"] for r in rows}
    return {
        "adjustment_window_days": int(raw.get("adjustment_window_days", settings.adjustment_window_days)),
        "min_savings_amount": float(raw.get("min_savings_amount", settings.min_savings_amount)),
        "expiring_soon_days": int(raw.get("expiring_soon_days", settings.expiring_soon_days)),
        "raw_file_retention_days": int(raw.get("raw_file_retention_days", settings.raw_file_retention_days)),
        "ntfy_url": raw.get("ntfy_url", settings.ntfy_url),
        "ntfy_topic": raw.get("ntfy_topic", settings.ntfy_topic),
        "webhook_url": raw.get("webhook_url", settings.webhook_url),
        "send_summary_webhooks": raw.get("send_summary_webhooks", "true" if settings.send_summary_webhooks else "false").lower() == "true",
        "enable_coupon_feed_sync": raw.get("enable_coupon_feed_sync", "true").lower() == "true",
        "check_for_updates": raw.get("check_for_updates", "true" if settings.check_for_updates else "false").lower() == "true",
    }


def save_prefs(conn: sqlite3.Connection, prefs: dict[str, Any], now_iso: str) -> None:
    for key, value in prefs.items():
        if isinstance(value, bool):
            stored = "true" if value else "false"
        else:
            stored = str(value)
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            """,
            (key, stored, now_iso),
        )


# ---------------------------------------------------------------------------
# Warehouses
# ---------------------------------------------------------------------------

def list_warehouses(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM warehouses WHERE is_active = 1 ORDER BY is_primary DESC, code ASC"
    ).fetchall()
    return _dict_rows(rows)


def create_warehouse(
    conn: sqlite3.Connection, payload: WarehouseCreateRequest, now_iso: str
) -> dict[str, Any]:
    if payload.is_primary:
        conn.execute("UPDATE warehouses SET is_primary = 0")
    cur = conn.execute(
        """
        INSERT INTO warehouses (code, name, address, is_primary, is_active, created_at)
        VALUES (?, ?, ?, ?, 1, ?)
        ON CONFLICT(code) DO UPDATE SET
            name=excluded.name,
            address=excluded.address,
            is_primary=excluded.is_primary,
            is_active=1
        """,
        (payload.code, payload.name.strip(), payload.address.strip(), 1 if payload.is_primary else 0, now_iso),
    )
    row = conn.execute("SELECT * FROM warehouses WHERE code = ?", (payload.code,)).fetchone()
    assert row is not None
    return dict(row)


def set_primary_warehouse(conn: sqlite3.Connection, warehouse_id: int) -> bool:
    exists = conn.execute(
        "SELECT id FROM warehouses WHERE id = ? AND is_active = 1", (warehouse_id,)
    ).fetchone()
    if not exists:
        return False
    conn.execute("UPDATE warehouses SET is_primary = 0")
    conn.execute("UPDATE warehouses SET is_primary = 1 WHERE id = ?", (warehouse_id,))
    return True


def delete_warehouse(conn: sqlite3.Connection, warehouse_id: int) -> bool:
    cur = conn.execute("DELETE FROM warehouses WHERE id = ?", (warehouse_id,))
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Receipts & items
# ---------------------------------------------------------------------------

def find_duplicate_receipt(
    conn: sqlite3.Connection,
    file_sha256: str = "",
    receipt_number: str = "",
    purchase_date: str = "",
    warehouse_id: int | None = None,
    subtotal: float | None = None,
) -> dict[str, Any] | None:
    """Return an existing receipt matching file hash, barcode/receipt #, or date+warehouse+subtotal."""
    sha = (file_sha256 or "").strip().lower()
    if sha:
        row = conn.execute(
            "SELECT id, purchase_date, warehouse_label, receipt_number, subtotal, 'file_hash' AS match_reason "
            "FROM receipts WHERE file_sha256 = ? LIMIT 1",
            (sha,),
        ).fetchone()
        if row:
            return dict(row)

    rnum = (receipt_number or "").strip()
    if len(rnum) >= 6:
        row = conn.execute(
            "SELECT id, purchase_date, warehouse_label, receipt_number, subtotal, 'receipt_number' AS match_reason "
            "FROM receipts WHERE receipt_number = ? LIMIT 1",
            (rnum,),
        ).fetchone()
        if row:
            return dict(row)

    if purchase_date and subtotal is not None and subtotal > 0:
        if warehouse_id is not None:
            row = conn.execute(
                "SELECT id, purchase_date, warehouse_label, receipt_number, subtotal, 'date_warehouse_subtotal' AS match_reason "
                "FROM receipts WHERE purchase_date = ? AND warehouse_id = ? AND ABS(COALESCE(subtotal, -1) - ?) < 0.02 LIMIT 1",
                (purchase_date, warehouse_id, subtotal),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT id, purchase_date, warehouse_label, receipt_number, subtotal, 'date_subtotal' AS match_reason "
                "FROM receipts WHERE purchase_date = ? AND ABS(COALESCE(subtotal, -1) - ?) < 0.02 LIMIT 1",
                (purchase_date, subtotal),
            ).fetchone()
        if row:
            return dict(row)
    return None


def create_receipt(
    conn: sqlite3.Connection,
    payload: ReceiptCreateRequest,
    window_days: int,
    retention_days: int,
    today: date,
    now_iso: str,
) -> dict[str, Any]:
    purchase_dt = date.fromisoformat(payload.purchase_date)
    expires_on = (purchase_dt + timedelta(days=window_days)).isoformat()

    raw_file_expires_at: str | None = None
    stored_filename = payload.stored_filename.strip()
    if stored_filename:
        if retention_days > 0:
            raw_file_expires_at = (today + timedelta(days=retention_days)).isoformat()
        elif retention_days == 0:
            raw_file_expires_at = today.isoformat()
        else:
            raw_file_expires_at = None

    warehouse_label = payload.warehouse_label.strip()
    if payload.warehouse_id and not warehouse_label:
        wh = conn.execute(
            "SELECT code, name FROM warehouses WHERE id = ?", (payload.warehouse_id,)
        ).fetchone()
        if wh:
            warehouse_label = f"#{wh['code']} {wh['name']}"

    computed_subtotal = payload.subtotal
    if computed_subtotal is None:
        computed_subtotal = round(
            sum(
                max(0.0, item.unit_price_paid - item.instant_savings_applied) * item.qty
                for item in payload.items
            ),
            2,
        )

    cur = conn.execute(
        """
        INSERT INTO receipts (
            receipt_number, purchase_date, warehouse_id, warehouse_label,
            channel, source, original_filename, stored_filename, raw_text,
            file_sha256, raw_file_expires_at, subtotal, notes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload.receipt_number.strip(),
            payload.purchase_date,
            payload.warehouse_id,
            warehouse_label,
            payload.channel,
            payload.source,
            payload.original_filename[:255],
            stored_filename,
            payload.raw_text,
            payload.file_sha256.strip().lower()[:64],
            raw_file_expires_at,
            computed_subtotal,
            payload.notes.strip(),
            now_iso,
        ),
    )
    receipt_id = int(cur.lastrowid)

    for item in payload.items:
        net_unit = round(max(0.0, item.unit_price_paid - item.instant_savings_applied), 2)
        line_total = round(net_unit * item.qty, 2)
        clean_name = (item.clean_name or item.raw_description or f"Item {item.item_number}").strip()
        conn.execute(
            """
            INSERT INTO receipt_items (
                receipt_id, item_number, raw_description, clean_name,
                qty, unit_price_paid, instant_savings_applied, net_unit_price,
                line_total, expires_on, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt_id,
                normalize_item_number(item.item_number),
                item.raw_description.strip(),
                clean_name,
                round(item.qty, 3),
                round(item.unit_price_paid, 2),
                round(item.instant_savings_applied, 2),
                net_unit,
                line_total,
                expires_on,
                now_iso,
            ),
        )

    return get_receipt(conn, receipt_id) or {"id": receipt_id}


def get_receipt(conn: sqlite3.Connection, receipt_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT r.*, w.code AS warehouse_code, w.name AS warehouse_name
        FROM receipts r
        LEFT JOIN warehouses w ON w.id = r.warehouse_id
        WHERE r.id = ?
        """,
        (receipt_id,),
    ).fetchone()
    if not row:
        return None
    receipt = dict(row)
    items = conn.execute(
        "SELECT * FROM receipt_items WHERE receipt_id = ? ORDER BY id ASC", (receipt_id,)
    ).fetchall()
    receipt["items"] = _dict_rows(items)
    return receipt


def list_receipts(conn: sqlite3.Connection, today: date) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT r.*,
               w.code AS warehouse_code,
               w.name AS warehouse_name,
               COUNT(ri.id) AS item_count,
               MIN(ri.expires_on) AS expires_on
        FROM receipts r
        LEFT JOIN warehouses w ON w.id = r.warehouse_id
        LEFT JOIN receipt_items ri ON ri.receipt_id = r.id
        GROUP BY r.id
        ORDER BY r.purchase_date DESC, r.id DESC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        if d.get("expires_on"):
            d["days_left"] = (date.fromisoformat(d["expires_on"]) - today).days
        else:
            d["days_left"] = None
        items = conn.execute(
            "SELECT * FROM receipt_items WHERE receipt_id = ? ORDER BY id ASC", (d["id"],)
        ).fetchall()
        d["items"] = _dict_rows(items)
        out.append(d)
    return out


def delete_receipt(conn: sqlite3.Connection, receipt_id: int) -> str | None:
    row = conn.execute("SELECT stored_filename FROM receipts WHERE id = ?", (receipt_id,)).fetchone()
    if not row:
        return None
    stored = row["stored_filename"] or ""
    conn.execute("DELETE FROM receipts WHERE id = ?", (receipt_id,))
    return stored


# ---------------------------------------------------------------------------
# Price observations / deals
# ---------------------------------------------------------------------------

def make_deal_dedup_key(
    item_number: str,
    source: str,
    warehouse_code: str | None,
    promo_type: str,
    promo_start: str,
    promo_end: str | None,
    promo_price: float | None,
    discount_amount: float | None,
    match_keywords: str = "",
) -> str:
    raw = "|".join(
        [
            item_number.strip().upper() if item_number.strip().upper() == "VAR" else normalize_item_number(item_number),
            source.strip().lower(),
            (warehouse_code or "ALL").strip().upper(),
            promo_type,
            promo_start,
            promo_end or "",
            "" if promo_price is None else f"{promo_price:.2f}",
            "" if discount_amount is None else f"{discount_amount:.2f}",
            match_keywords.strip().lower(),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def upsert_keyword_observation(
    conn: sqlite3.Connection,
    item_name: str,
    keywords: list[str],
    discount_amount: float,
    promo_start: str,
    promo_end: str | None,
    source: str,
    source_url: str,
    notes: str,
    now_iso: str,
    quantity_limit: int | None = None,
) -> dict[str, Any]:
    """Store a variable-SKU coupon book offer (e.g. 'Item numbers vary' like Huggies)."""
    kw_str = ",".join(sorted(set(k.lower().strip() for k in keywords if len(k.strip()) >= 5)))
    dedup_key = make_deal_dedup_key(
        "VAR",
        source,
        None,
        "amount_off",
        promo_start,
        promo_end,
        None,
        discount_amount,
        match_keywords=kw_str,
    )
    conn.execute(
        """
        INSERT INTO price_observations (
            item_number, item_name, warehouse_code, source, promo_type,
            promo_price, discount_amount, promo_start, promo_end,
            quantity_limit, source_url, notes, dedup_key, fetched_at, match_keywords, match_mode
        ) VALUES ('VAR', ?, NULL, ?, 'amount_off', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'keyword')
        ON CONFLICT(dedup_key) DO UPDATE SET
            item_name=CASE WHEN excluded.item_name != '' THEN excluded.item_name ELSE price_observations.item_name END,
            source_url=CASE WHEN excluded.source_url != '' THEN excluded.source_url ELSE price_observations.source_url END,
            quantity_limit=COALESCE(excluded.quantity_limit, price_observations.quantity_limit),
            fetched_at=excluded.fetched_at
        """,
        (
            item_name.strip()[:200],
            source.strip(),
            round(discount_amount, 2),
            promo_start,
            promo_end,
            quantity_limit,
            source_url.strip(),
            notes.strip()[:500],
            dedup_key,
            now_iso,
            kw_str,
        ),
    )
    row = conn.execute(
        "SELECT * FROM price_observations WHERE dedup_key = ?", (dedup_key,)
    ).fetchone()
    assert row is not None
    return dict(row)


def upsert_price_observation(
    conn: sqlite3.Connection, payload: DealCreateRequest, now_iso: str
) -> dict[str, Any]:
    if payload.promo_type == "fixed_price" and payload.promo_price is None:
        raise ValueError("promo_price is required when promo_type is 'fixed_price'.")
    if payload.promo_type == "amount_off" and payload.discount_amount is None:
        raise ValueError("discount_amount is required when promo_type is 'amount_off'.")

    item_num = normalize_item_number(payload.item_number)
    dedup_key = make_deal_dedup_key(
        item_num,
        payload.source,
        payload.warehouse_code,
        payload.promo_type,
        payload.promo_start,
        payload.promo_end,
        payload.promo_price,
        payload.discount_amount,
    )
    conn.execute(
        """
        INSERT INTO price_observations (
            item_number, item_name, warehouse_code, source, promo_type,
            promo_price, discount_amount, promo_start, promo_end,
            quantity_limit, source_url, notes, dedup_key, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(dedup_key) DO UPDATE SET
            item_name=CASE WHEN excluded.item_name != '' THEN excluded.item_name ELSE price_observations.item_name END,
            source_url=CASE WHEN excluded.source_url != '' THEN excluded.source_url ELSE price_observations.source_url END,
            notes=CASE WHEN excluded.notes != '' THEN excluded.notes ELSE price_observations.notes END,
            quantity_limit=COALESCE(excluded.quantity_limit, price_observations.quantity_limit),
            fetched_at=excluded.fetched_at
        """,
        (
            item_num,
            payload.item_name.strip(),
            payload.warehouse_code,
            payload.source.strip(),
            payload.promo_type,
            None if payload.promo_price is None else round(payload.promo_price, 2),
            None if payload.discount_amount is None else round(payload.discount_amount, 2),
            payload.promo_start,
            payload.promo_end,
            payload.quantity_limit,
            payload.source_url.strip(),
            payload.notes.strip(),
            dedup_key,
            now_iso,
        ),
    )
    row = conn.execute(
        "SELECT * FROM price_observations WHERE dedup_key = ?", (dedup_key,)
    ).fetchone()
    assert row is not None
    return dict(row)


def list_price_observations(
    conn: sqlite3.Connection, active_only: bool = False, today: date | None = None
) -> list[dict[str, Any]]:
    if active_only and today is not None:
        t = today.isoformat()
        rows = conn.execute(
            """
            SELECT * FROM price_observations
            WHERE promo_start <= ? AND (promo_end IS NULL OR promo_end >= ?)
            ORDER BY promo_start DESC, id DESC
            """,
            (t, t),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM price_observations ORDER BY promo_start DESC, id DESC"
        ).fetchall()
    return _dict_rows(rows)


def update_receipt(
    conn: sqlite3.Connection,
    receipt_id: int,
    payload: Any,
    window_days: int,
) -> dict[str, Any] | None:
    row = conn.execute("SELECT id FROM receipts WHERE id = ?", (receipt_id,)).fetchone()
    if not row:
        return None
    warehouse_label = ""
    wh_id = None if payload.channel == "online" else payload.warehouse_id
    if payload.channel == "online":
        warehouse_label = "Costco.com (Online)"
    elif wh_id is not None:
        wh = conn.execute("SELECT code, name FROM warehouses WHERE id = ?", (wh_id,)).fetchone()
        if wh:
            warehouse_label = f"#{wh['code']} {wh['name']}"
    conn.execute(
        """
        UPDATE receipts
        SET purchase_date = ?,
            warehouse_id = ?,
            warehouse_label = ?,
            channel = ?,
            receipt_number = ?,
            notes = ?
        WHERE id = ?
        """,
        (
            payload.purchase_date,
            wh_id,
            warehouse_label,
            payload.channel,
            payload.receipt_number.strip(),
            payload.notes.strip(),
            receipt_id,
        ),
    )
    # Recalculate adjustment window expiration for all items on this receipt
    new_expires = (date.fromisoformat(payload.purchase_date) + timedelta(days=window_days)).isoformat()
    conn.execute(
        "UPDATE receipt_items SET expires_on = ? WHERE receipt_id = ?",
        (new_expires, receipt_id),
    )
    return get_receipt(conn, receipt_id)


def add_receipt_item(
    conn: sqlite3.Connection,
    receipt_id: int,
    item: Any,
    window_days: int,
    now_iso: str,
) -> dict[str, Any] | None:
    rec = conn.execute(
        "SELECT id, purchase_date FROM receipts WHERE id = ?", (receipt_id,)
    ).fetchone()
    if not rec:
        return None
    expires_on = (date.fromisoformat(rec["purchase_date"]) + timedelta(days=window_days)).isoformat()
    net_unit = round(max(0.0, float(item.unit_price_paid) - float(item.instant_savings_applied)), 2)
    line_total = round(net_unit * float(item.qty), 2)
    clean_name = (item.clean_name or item.raw_description or f"Item {item.item_number}").strip()
    cur = conn.execute(
        """
        INSERT INTO receipt_items (
            receipt_id, item_number, raw_description, clean_name,
            qty, unit_price_paid, instant_savings_applied, net_unit_price,
            line_total, expires_on, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            receipt_id,
            normalize_item_number(item.item_number),
            (item.raw_description or clean_name).strip(),
            clean_name,
            round(float(item.qty), 3),
            round(float(item.unit_price_paid), 2),
            round(float(item.instant_savings_applied), 2),
            net_unit,
            line_total,
            expires_on,
            now_iso,
        ),
    )
    new_sub = conn.execute(
        "SELECT COALESCE(SUM(line_total), 0.0) FROM receipt_items WHERE receipt_id = ?",
        (receipt_id,),
    ).fetchone()[0]
    conn.execute(
        "UPDATE receipts SET subtotal = ? WHERE id = ?",
        (round(float(new_sub), 2), receipt_id),
    )
    row = conn.execute("SELECT * FROM receipt_items WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row) if row else None


def delete_receipt_item(conn: sqlite3.Connection, item_id: int) -> bool:
    row = conn.execute(
        "SELECT receipt_id FROM receipt_items WHERE id = ?", (item_id,)
    ).fetchone()
    if not row:
        return False
    receipt_id = int(row["receipt_id"])
    conn.execute("DELETE FROM receipt_items WHERE id = ?", (item_id,))
    new_sub = conn.execute(
        "SELECT COALESCE(SUM(line_total), 0.0) FROM receipt_items WHERE receipt_id = ?",
        (receipt_id,),
    ).fetchone()[0]
    conn.execute(
        "UPDATE receipts SET subtotal = ? WHERE id = ?",
        (round(float(new_sub), 2), receipt_id),
    )
    return True


def update_receipt_item(
    conn: sqlite3.Connection, item_id: int, payload: Any
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, receipt_id FROM receipt_items WHERE id = ?", (item_id,)
    ).fetchone()
    if not row:
        return None
    receipt_id = int(row["receipt_id"])
    item_num = normalize_item_number(payload.item_number)
    clean_name = payload.clean_name.strip()
    qty = float(payload.qty)
    unit_paid = round(float(payload.unit_price_paid), 2)
    inst_saved = round(float(payload.instant_savings_applied), 2)
    net_unit = round(max(0.0, unit_paid - inst_saved), 2)
    line_total = round(net_unit * qty, 2)

    conn.execute(
        """
        UPDATE receipt_items
        SET item_number = ?,
            clean_name = ?,
            raw_description = CASE WHEN raw_description = '' THEN ? ELSE raw_description END,
            qty = ?,
            unit_price_paid = ?,
            instant_savings_applied = ?,
            net_unit_price = ?,
            line_total = ?
        WHERE id = ?
        """,
        (item_num, clean_name, clean_name, qty, unit_paid, inst_saved, net_unit, line_total, item_id),
    )

    # Recompute parent receipt subtotal from updated line items
    new_sub = conn.execute(
        "SELECT COALESCE(SUM(net_unit_price * qty), 0.0) FROM receipt_items WHERE receipt_id = ?",
        (receipt_id,),
    ).fetchone()[0]
    conn.execute(
        "UPDATE receipts SET subtotal = ? WHERE id = ?",
        (round(float(new_sub), 2), receipt_id),
    )

    updated = conn.execute(
        "SELECT * FROM receipt_items WHERE id = ?", (item_id,)
    ).fetchone()
    return dict(updated) if updated else None


def update_price_observation(
    conn: sqlite3.Connection, observation_id: int, payload: Any, now_iso: str
) -> dict[str, Any] | None:
    if payload.promo_type == "fixed_price" and payload.promo_price is None:
        raise ValueError("promo_price is required when promo_type is 'fixed_price'.")
    if payload.promo_type == "amount_off" and payload.discount_amount is None:
        raise ValueError("discount_amount is required when promo_type is 'amount_off'.")

    existing = conn.execute(
        "SELECT * FROM price_observations WHERE id = ?", (observation_id,)
    ).fetchone()
    if not existing:
        return None

    promo_price = None if payload.promo_type != "fixed_price" else round(float(payload.promo_price), 2)
    discount_amount = None if payload.promo_type != "amount_off" else round(float(payload.discount_amount), 2)
    final_item_number = existing["item_number"]
    if existing["match_mode"] != "keyword" and existing["item_number"] != "VAR" and getattr(payload, "item_number", None):
        final_item_number = normalize_item_number(payload.item_number)

    new_key = make_deal_dedup_key(
        final_item_number,
        existing["source"],
        payload.warehouse_code,
        payload.promo_type,
        payload.promo_start,
        payload.promo_end,
        promo_price,
        discount_amount,
        match_keywords=existing["match_keywords"] or "",
    )
    # Keep existing dedup_key if another row already owns the computed key
    collision = conn.execute(
        "SELECT id FROM price_observations WHERE dedup_key = ? AND id != ?",
        (new_key, observation_id),
    ).fetchone()
    final_key = existing["dedup_key"] if collision else new_key

    conn.execute(
        """
        UPDATE price_observations
        SET item_number = ?,
            item_name = ?,
            warehouse_code = ?,
            promo_type = ?,
            promo_price = ?,
            discount_amount = ?,
            promo_start = ?,
            promo_end = ?,
            quantity_limit = ?,
            dedup_key = ?,
            fetched_at = ?
        WHERE id = ?
        """,
        (
            final_item_number,
            payload.item_name.strip()[:200],
            payload.warehouse_code,
            payload.promo_type,
            promo_price,
            discount_amount,
            payload.promo_start,
            payload.promo_end,
            payload.quantity_limit,
            final_key,
            now_iso,
            observation_id,
        ),
    )
    updated = conn.execute(
        "SELECT * FROM price_observations WHERE id = ?", (observation_id,)
    ).fetchone()
    return dict(updated) if updated else None


def delete_price_observation(conn: sqlite3.Connection, observation_id: int) -> bool:
    cur = conn.execute("DELETE FROM price_observations WHERE id = ?", (observation_id,))
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Adjustments & History
# ---------------------------------------------------------------------------

_ADJUSTMENT_JOIN_SQL = """
SELECT
    a.*,
    ri.receipt_id,
    ri.item_number,
    ri.raw_description,
    ri.clean_name,
    ri.qty,
    ri.unit_price_paid,
    ri.instant_savings_applied,
    ri.net_unit_price,
    ri.line_total,
    ri.expires_on,
    r.purchase_date,
    r.receipt_number,
    r.warehouse_label,
    r.channel,
    w.code AS purchase_warehouse_code,
    w.name AS purchase_warehouse_name,
    po.item_name AS deal_item_name,
    po.warehouse_code AS deal_warehouse_code,
    po.source AS deal_source,
    po.promo_type,
    po.promo_price,
    po.discount_amount,
    po.promo_start,
    po.promo_end,
    po.quantity_limit,
    po.source_url,
    po.notes AS deal_notes
FROM adjustments a
JOIN receipt_items ri ON ri.id = a.receipt_item_id
JOIN receipts r ON r.id = ri.receipt_id
LEFT JOIN warehouses w ON w.id = r.warehouse_id
JOIN price_observations po ON po.id = a.observation_id
"""


def list_adjustments(
    conn: sqlite3.Connection,
    statuses: list[str],
    today: date,
    dedupe_best_per_item: bool = True,
) -> list[dict[str, Any]]:
    if not statuses:
        return []
    placeholders = ",".join("?" for _ in statuses)
    rows = conn.execute(
        f"{_ADJUSTMENT_JOIN_SQL} WHERE a.status IN ({placeholders}) ORDER BY ri.expires_on ASC, a.total_savings DESC",
        tuple(statuses),
    ).fetchall()
    items: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["days_left"] = (date.fromisoformat(d["expires_on"]) - today).days
        d["days_until_promo"] = (date.fromisoformat(d["promo_start"]) - today).days
        d["promo_days_left"] = (
            (date.fromisoformat(d["promo_end"]) - today).days if d.get("promo_end") else None
        )
        d["display_name"] = d.get("clean_name") or d.get("deal_item_name") or f"Item {d['item_number']}"
        items.append(d)

    if not dedupe_best_per_item:
        return items

    best: dict[int, dict[str, Any]] = {}
    match_rank = {"exact": 3, "partial_item": 2, "keyword": 1}
    for item in items:
        key = item["receipt_item_id"]
        prev = best.get(key)
        cur_score = (item["total_savings"], match_rank.get(item.get("match_type", "exact"), 0))
        prev_score = (
            (prev["total_savings"], match_rank.get(prev.get("match_type", "exact"), 0))
            if prev is not None
            else None
        )
        if prev is None or cur_score > prev_score:
            best[key] = item
    return sorted(best.values(), key=lambda x: (x["days_left"], -x["total_savings"]))


def update_adjustment_status(
    conn: sqlite3.Connection,
    adjustment_id: int,
    action: str,
    actual_refund: float | None,
    notes: str,
    now_iso: str,
    today: date,
) -> dict[str, Any] | None:
    row = conn.execute(
        f"{_ADJUSTMENT_JOIN_SQL} WHERE a.id = ?", (adjustment_id,)
    ).fetchone()
    if not row:
        return None

    if action == "adjusted":
        refund_val = round(actual_refund if actual_refund is not None else float(row["total_savings"]), 2)
        conn.execute(
            """
            UPDATE adjustments
            SET status = 'adjusted', adjusted_at = ?, actual_refund = ?, notes = ?, updated_at = ?
            WHERE id = ?
            """,
            (now_iso, refund_val, notes.strip(), now_iso, adjustment_id),
        )
    elif action == "dismissed":
        conn.execute(
            """
            UPDATE adjustments
            SET status = 'dismissed', notes = ?, updated_at = ?
            WHERE id = ?
            """,
            (notes.strip(), now_iso, adjustment_id),
        )
    elif action == "reopen":
        promo_start = date.fromisoformat(row["promo_start"])
        expires_on = date.fromisoformat(row["expires_on"])
        if expires_on < today:
            new_status = "expired"
        elif promo_start > today:
            new_status = "upcoming"
        else:
            new_status = "eligible"
        conn.execute(
            """
            UPDATE adjustments
            SET status = ?, adjusted_at = NULL, actual_refund = NULL, notes = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_status, notes.strip(), now_iso, adjustment_id),
        )

    updated = conn.execute(
        f"{_ADJUSTMENT_JOIN_SQL} WHERE a.id = ?", (adjustment_id,)
    ).fetchone()
    return dict(updated) if updated else None


def get_dashboard_summary(conn: sqlite3.Connection, today: date, expiring_soon_days: int) -> dict[str, Any]:
    eligible = list_adjustments(conn, ["eligible"], today, dedupe_best_per_item=True)
    upcoming = list_adjustments(conn, ["upcoming"], today, dedupe_best_per_item=True)
    adjusted = list_adjustments(conn, ["adjusted"], today, dedupe_best_per_item=False)

    receipt_count = conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
    active_items_count = conn.execute(
        "SELECT COUNT(*) FROM receipt_items WHERE expires_on >= ?", (today.isoformat(),)
    ).fetchone()[0]
    deals_count = conn.execute(
        "SELECT COUNT(*) FROM price_observations WHERE promo_end IS NULL OR promo_end >= ?",
        (today.isoformat(),),
    ).fetchone()[0]
    checkout_instant_savings = round(
        float(
            conn.execute(
                "SELECT COALESCE(SUM(instant_savings_applied * qty), 0) FROM receipt_items"
            ).fetchone()[0]
        ),
        2,
    )

    total_eligible = round(sum(i["total_savings"] for i in eligible), 2)
    total_upcoming = round(sum(i["total_savings"] for i in upcoming), 2)
    lifetime_saved = round(
        sum(float(i["actual_refund"] if i["actual_refund"] is not None else i["total_savings"]) for i in adjusted),
        2,
    )
    expiring_soon_count = sum(1 for i in eligible if 0 <= i["days_left"] <= expiring_soon_days)
    earliest_days_left = min((i["days_left"] for i in eligible), default=None)

    return {
        "eligible_count": len(eligible),
        "eligible_total": total_eligible,
        "upcoming_count": len(upcoming),
        "upcoming_total": total_upcoming,
        "expiring_soon_count": expiring_soon_count,
        "earliest_days_left": earliest_days_left,
        "adjusted_count": len(adjusted),
        "lifetime_saved": lifetime_saved,
        "checkout_instant_savings": checkout_instant_savings,
        "receipt_count": receipt_count,
        "active_items_count": active_items_count,
        "deals_count": deals_count,
    }


def _month_shift(year: int, month: int, delta: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + delta
    return total // 12, (total % 12) + 1


def get_spending_analytics(conn: sqlite3.Connection, today: date) -> dict[str, Any]:
    """Compute 100% local SQLite spending and savings analytics for /history."""
    since_30 = (today - timedelta(days=29)).isoformat()
    since_90 = (today - timedelta(days=89)).isoformat()

    totals = conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN r.purchase_date >= ? THEN ri.net_unit_price * ri.qty ELSE 0 END), 0.0) AS spend_30d,
            COALESCE(SUM(CASE WHEN r.purchase_date >= ? THEN ri.net_unit_price * ri.qty ELSE 0 END), 0.0) AS spend_90d,
            COALESCE(SUM(ri.net_unit_price * ri.qty), 0.0) AS spend_total,
            COALESCE(SUM(ri.instant_savings_applied * ri.qty), 0.0) AS total_tpd
        FROM receipt_items ri
        JOIN receipts r ON r.id = ri.receipt_id
        """,
        (since_30, since_90),
    ).fetchone()

    spend_30d = round(float(totals["spend_30d"]), 2)
    spend_90d = round(float(totals["spend_90d"]), 2)
    spend_total = round(float(totals["spend_total"]), 2)
    total_tpd = round(float(totals["total_tpd"]), 2)

    claimed_row = conn.execute(
        "SELECT COALESCE(SUM(COALESCE(actual_refund, total_savings)), 0.0) AS total_claimed FROM adjustments WHERE status = 'adjusted'"
    ).fetchone()
    total_claimed = round(float(claimed_row["total_claimed"]), 2)
    total_saved = round(total_tpd + total_claimed, 2)
    gross_spend = spend_total + total_tpd
    savings_rate_pct = round((total_saved / gross_spend) * 100.0, 1) if gross_spend > 0 else 0.0

    # Last 6 calendar months (oldest to newest)
    month_keys = [
        f"{y:04d}-{m:02d}"
        for y, m in (_month_shift(today.year, today.month, offset) for offset in range(-5, 1))
    ]
    monthly_map: dict[str, dict[str, Any]] = {
        mk: {"month": mk, "spend": 0.0, "tpd": 0.0, "claimed": 0.0, "saved": 0.0}
        for mk in month_keys
    }
    first_month = month_keys[0]

    for row in conn.execute(
        """
        SELECT
            substr(r.purchase_date, 1, 7) AS ym,
            COALESCE(SUM(ri.net_unit_price * ri.qty), 0.0) AS spend,
            COALESCE(SUM(ri.instant_savings_applied * ri.qty), 0.0) AS tpd
        FROM receipt_items ri
        JOIN receipts r ON r.id = ri.receipt_id
        WHERE substr(r.purchase_date, 1, 7) >= ?
        GROUP BY ym
        """,
        (first_month,),
    ).fetchall():
        entry = monthly_map.get(row["ym"])
        if entry is not None:
            entry["spend"] = round(float(row["spend"]), 2)
            entry["tpd"] = round(float(row["tpd"]), 2)

    for row in conn.execute(
        """
        SELECT
            substr(COALESCE(a.adjusted_at, r.purchase_date), 1, 7) AS ym,
            COALESCE(SUM(COALESCE(a.actual_refund, a.total_savings)), 0.0) AS claimed
        FROM adjustments a
        JOIN receipt_items ri ON ri.id = a.receipt_item_id
        JOIN receipts r ON r.id = ri.receipt_id
        WHERE a.status = 'adjusted'
          AND substr(COALESCE(a.adjusted_at, r.purchase_date), 1, 7) >= ?
        GROUP BY ym
        """,
        (first_month,),
    ).fetchall():
        entry = monthly_map.get(row["ym"])
        if entry is not None:
            entry["claimed"] = round(float(row["claimed"]), 2)

    monthly: list[dict[str, Any]] = []
    max_spend = 0.0
    for mk in month_keys:
        entry = monthly_map[mk]
        entry["saved"] = round(entry["tpd"] + entry["claimed"], 2)
        if entry["spend"] > max_spend:
            max_spend = entry["spend"]
        monthly.append(entry)
    for entry in monthly:
        entry["bar_pct"] = round((entry["spend"] / max_spend) * 100.0, 1) if max_spend > 0 else 0.0

    top_rows = conn.execute(
        """
        SELECT
            ri.item_number,
            COALESCE(NULLIF(ri.clean_name, ''), NULLIF(po.item_name, ''), 'Item ' || ri.item_number) AS display_name,
            COUNT(*) AS count,
            COALESCE(SUM(COALESCE(a.actual_refund, a.total_savings)), 0.0) AS saved
        FROM adjustments a
        JOIN receipt_items ri ON ri.id = a.receipt_item_id
        JOIN price_observations po ON po.id = a.observation_id
        WHERE a.status = 'adjusted'
        GROUP BY ri.item_number, display_name
        ORDER BY saved DESC
        LIMIT 5
        """
    ).fetchall()
    top_saved = [
        {
            "item_number": r["item_number"],
            "display_name": r["display_name"],
            "count": int(r["count"]),
            "saved": round(float(r["saved"]), 2),
        }
        for r in top_rows
    ]

    return {
        "spend_30d": spend_30d,
        "spend_90d": spend_90d,
        "spend_total": spend_total,
        "total_tpd": total_tpd,
        "total_claimed": total_claimed,
        "total_saved": total_saved,
        "savings_rate_pct": savings_rate_pct,
        "monthly": monthly,
        "top_saved": top_saved,
        "has_activity": spend_total > 0 or total_saved > 0,
    }


# ---------------------------------------------------------------------------
# Source health & notifications
# ---------------------------------------------------------------------------

def update_source_health(
    conn: sqlite3.Connection,
    source_name: str,
    status: str,
    message: str,
    items_found: int,
    now_iso: str,
    is_ok: bool = False,
) -> None:
    if is_ok:
        conn.execute(
            """
            UPDATE source_health
            SET status = ?, last_run_at = ?, last_ok_at = ?, last_message = ?, items_found = ?
            WHERE source_name = ?
            """,
            (status, now_iso, now_iso, message[:500], items_found, source_name),
        )
    else:
        conn.execute(
            """
            UPDATE source_health
            SET status = ?, last_run_at = ?, last_message = ?, items_found = ?
            WHERE source_name = ?
            """,
            (status, now_iso, message[:500], items_found, source_name),
        )


def list_source_health(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM source_health ORDER BY tier ASC, source_name ASC").fetchall()
    return _dict_rows(rows)


def log_notification(
    conn: sqlite3.Connection,
    event_type: str,
    target: str,
    title: str,
    body: str,
    status: str,
    detail: str,
    now_iso: str,
) -> None:
    conn.execute(
        """
        INSERT INTO notification_log (event_type, target, title, body, status, detail, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (event_type, target, title[:200], body[:2000], status, detail[:500], now_iso),
    )


def list_notifications(conn: sqlite3.Connection, limit: int = 25) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM notification_log ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    return _dict_rows(rows)
