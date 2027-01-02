"""Notification dispatchers (ntfy & generic/Home Assistant webhooks)."""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import Settings
from app.repositories import get_dashboard_summary, get_prefs, list_adjustments, log_notification


def _is_safe_http_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
        return parsed.scheme in {"http", "https"} and bool(parsed.netloc)
    except Exception:
        return False


def _build_summary_snapshot(conn: sqlite3.Connection, settings: Settings) -> tuple[dict[str, Any], str]:
    today = settings.today()
    prefs = get_prefs(conn, settings)
    summary = get_dashboard_summary(conn, today, int(prefs["expiring_soon_days"]))
    eligible = list_adjustments(conn, ["eligible"], today)
    if eligible:
        top = eligible[0]
        summary_text = (
            f"{summary['eligible_count']} ready (${summary['eligible_total']:.2f}) · "
            f"Top: {top['display_name']} (#{top['item_number']}, {top['days_left']}d left)"
        )
    else:
        summary_text = (
            f"0 ready | Claimed ${summary['lifetime_saved']:.2f} | "
            f"Checkout TPD ${summary['checkout_instant_savings']:.2f} | "
            f"{summary['deals_count']} deals"
        )
    return summary, summary_text[:255]


def send_notification(
    conn: sqlite3.Connection,
    settings: Settings,
    event_type: str,
    title: str,
    body: str,
    payload: dict[str, Any],
) -> list[dict[str, str]]:
    """Send a notification to every configured channel and log results."""
    prefs = get_prefs(conn, settings)
    now_iso = settings.now_iso()
    results: list[dict[str, str]] = []
    summary, summary_text = _build_summary_snapshot(conn, settings)

    ntfy_url = (prefs.get("ntfy_url") or "").strip().rstrip("/")
    ntfy_topic = (prefs.get("ntfy_topic") or "").strip().lstrip("/")
    if ntfy_url and ntfy_topic:
        full_url = f"{ntfy_url}/{ntfy_topic}"
        if not _is_safe_http_url(full_url):
            log_notification(conn, event_type, "ntfy", title, body, "error", "Invalid ntfy URL", now_iso)
            results.append({"target": "ntfy", "status": "error", "detail": "Invalid URL"})
        else:
            headers = {"Title": title, "Tags": "moneybag,shopping_cart"}
            if settings.ntfy_token:
                headers["Authorization"] = f"Bearer {settings.ntfy_token}"
            try:
                resp = httpx.post(full_url, content=body.encode("utf-8"), headers=headers, timeout=10)
                resp.raise_for_status()
                log_notification(conn, event_type, "ntfy", title, body, "sent", f"HTTP {resp.status_code}", now_iso)
                results.append({"target": "ntfy", "status": "sent", "detail": f"HTTP {resp.status_code}"})
            except Exception as exc:
                log_notification(conn, event_type, "ntfy", title, body, "error", str(exc)[:300], now_iso)
                results.append({"target": "ntfy", "status": "error", "detail": str(exc)[:200]})

    webhook_url = (prefs.get("webhook_url") or "").strip()
    if webhook_url:
        if not _is_safe_http_url(webhook_url):
            log_notification(conn, event_type, "webhook", title, body, "error", "Invalid webhook URL", now_iso)
            results.append({"target": "webhook", "status": "error", "detail": "Invalid URL"})
        else:
            headers = {"Content-Type": "application/json"}
            if settings.webhook_token:
                headers["Authorization"] = f"Bearer {settings.webhook_token}"
            event_payload = {
                "event": event_type,
                "title": title,
                "message": body,
                "sent_at": now_iso,
                "summary": summary,
                "summary_text": summary_text,
                **payload,
            }
            try:
                resp = httpx.post(webhook_url, json=event_payload, headers=headers, timeout=10)
                resp.raise_for_status()
                log_notification(conn, event_type, "webhook", title, body, "sent", f"HTTP {resp.status_code}", now_iso)
                results.append({"target": "webhook", "status": "sent", "detail": f"HTTP {resp.status_code}"})
            except Exception as exc:
                log_notification(conn, event_type, "webhook", title, body, "error", str(exc)[:300], now_iso)
                results.append({"target": "webhook", "status": "error", "detail": str(exc)[:200]})

    if not results:
        log_notification(
            conn,
            event_type,
            "none",
            title,
            body,
            "skipped",
            "No notification channels configured in Settings.",
            now_iso,
        )
        results.append({"target": "none", "status": "skipped", "detail": "No channels configured"})

    return results


def dispatch_pending_alerts(
    conn: sqlite3.Connection,
    settings: Settings,
    today: date,
) -> dict[str, Any]:
    """Bundle newly eligible and soon-expiring adjustments into clean alerts."""
    prefs = get_prefs(conn, settings)
    expiring_days = int(prefs["expiring_soon_days"])
    now_iso = settings.now_iso()

    eligible = list_adjustments(conn, ["eligible"], today, dedupe_best_per_item=True)
    new_items = [i for i in eligible if not i.get("notified_eligible_at")]
    expiring_items = [
        i
        for i in eligible
        if 0 <= i["days_left"] <= expiring_days and not i.get("notified_expiring_at")
    ]

    dispatched = 0
    if new_items:
        total = round(sum(i["total_savings"] for i in new_items), 2)
        lines = [
            f"• {i['display_name']} (#{i['item_number']}): save ${i['total_savings']:.2f} — {i['days_left']}d left"
            for i in new_items[:8]
        ]
        if len(new_items) > 8:
            lines.append(f"• …and {len(new_items) - 8} more")
        title = f"Costco: {len(new_items)} price adjustment{'s' if len(new_items) != 1 else ''} (${total:.2f})"
        body = "\n".join(lines)
        results = send_notification(
            conn,
            settings,
            "eligible_bundle",
            title,
            body,
            {
                "count": len(new_items),
                "total_savings": total,
                "items": [
                    {
                        "adjustment_id": i["id"],
                        "item_number": i["item_number"],
                        "name": i["display_name"],
                        "savings": i["total_savings"],
                        "days_left": i["days_left"],
                        "warehouse": i["warehouse_label"],
                    }
                    for i in new_items
                ],
            },
        )
        if any(r["status"] == "sent" for r in results):
            for i in new_items:
                conn.execute(
                    "UPDATE adjustments SET notified_eligible_at = ? WHERE id = ?",
                    (now_iso, i["id"]),
                )
            dispatched += 1

    if expiring_items:
        total = round(sum(i["total_savings"] for i in expiring_items), 2)
        lines = [
            f"• {i['display_name']} (#{i['item_number']}): ${i['total_savings']:.2f} expires in {i['days_left']}d"
            for i in expiring_items[:8]
        ]
        title = f"Expiring soon: {len(expiring_items)} Costco adjustment{'s' if len(expiring_items) != 1 else ''} (${total:.2f})"
        body = "\n".join(lines)
        results = send_notification(
            conn,
            settings,
            "expiring_bundle",
            title,
            body,
            {"count": len(expiring_items), "total_savings": total},
        )
        if any(r["status"] == "sent" for r in results):
            for i in expiring_items:
                conn.execute(
                    "UPDATE adjustments SET notified_expiring_at = ? WHERE id = ?",
                    (now_iso, i["id"]),
                )
            dispatched += 1

    return {
        "new_items": len(new_items),
        "expiring_items": len(expiring_items),
        "bundles_sent": dispatched,
    }


def notify_sync_degraded(
    conn: sqlite3.Connection,
    settings: Settings,
    source_name: str,
    message: str,
) -> list[dict[str, str]]:
    """Alert once when a promo source transitions from healthy to degraded."""
    return send_notification(
        conn,
        settings,
        event_type="sync_degraded",
        title=f"Costco Adjust: {source_name} sync degraded",
        body=(
            f"Automated deal source '{source_name}' could not sync cleanly:\n{message}\n\n"
            "Existing deals remain active; check the Deals tab for source health."
        ),
        payload={"source": source_name, "detail": message[:300]},
    )


def push_summary_webhook(conn: sqlite3.Connection, settings: Settings) -> bool:
    """Silently push current stats snapshot to webhook_url (no phone alert spam)."""
    prefs = get_prefs(conn, settings)
    if not prefs.get("send_summary_webhooks", True):
        return False
    webhook_url = (prefs.get("webhook_url") or "").strip()
    if not webhook_url or not _is_safe_http_url(webhook_url):
        return False
    summary, summary_text = _build_summary_snapshot(conn, settings)
    headers = {"Content-Type": "application/json"}
    if settings.webhook_token:
        headers["Authorization"] = f"Bearer {settings.webhook_token}"
    try:
        resp = httpx.post(
            webhook_url,
            json={
                "event": "summary_update",
                "sent_at": settings.now_iso(),
                "summary": summary,
                "summary_text": summary_text,
            },
            headers=headers,
            timeout=5,
        )
        resp.raise_for_status()
        return True
    except Exception:
        return False
