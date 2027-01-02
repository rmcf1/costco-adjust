"""FastAPI application entrypoint for Costco Adjust."""

from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import io
import json
import os
import secrets
import sqlite3
import tempfile
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask

from app import __version__
from app.config import Settings, get_settings
from app.db import get_conn, init_db
from app.models import (
    AdjustmentActionRequest,
    DealCreateRequest,
    DealImportTextRequest,
    DealUpdateRequest,
    PasteTextRequest,
    ReceiptCreateRequest,
    ReceiptItemInput,
    ReceiptItemUpdateRequest,
    ReceiptUpdateRequest,
    SettingsUpdateRequest,
    WarehouseCreateRequest,
)
from app.repositories import (
    add_receipt_item,
    create_receipt,
    create_warehouse,
    delete_price_observation,
    delete_receipt,
    delete_receipt_item,
    delete_warehouse,
    find_duplicate_receipt,
    get_dashboard_summary,
    get_prefs,
    get_spending_analytics,
    list_adjustments,
    list_notifications,
    list_price_observations,
    list_receipts,
    list_source_health,
    list_warehouses,
    save_prefs,
    set_primary_warehouse,
    update_adjustment_status,
    update_price_observation,
    update_receipt,
    update_receipt_item,
    upsert_price_observation,
)
from app.services.guide import load_user_guide_html
from app.services.matcher import recompute_adjustments
from app.services.notifications import dispatch_pending_alerts, push_summary_webhook, send_notification
from app.services.parser import (
    detect_ocr_capabilities,
    extract_text_from_image,
    extract_text_from_pdf,
    is_valid_image_bytes,
    parse_json_receipt,
    parse_json_receipts,
    parse_receipt_text,
    parse_with_vision_ai,
)
from app.services.retention import cleanup_expired_files, remove_uploaded_file, safe_resolve_upload
from app.services.scheduler import run_sync_cycle, scheduler_loop
from app.services.update_check import check_for_updates, get_cached_update_status
from app.sources.manual_deals import parse_deals_text

BASE_DIR = Path(__file__).resolve().parent
ALLOWED_UPLOAD_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".txt", ".json"}
EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def _csv_safe(value: Any) -> str:
    s = "" if value is None else str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    cfg = custom_settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(cfg)
        stop_event = asyncio.Event()
        task = asyncio.create_task(scheduler_loop(cfg, stop_event))
        try:
            yield
        finally:
            stop_event.set()
            try:
                await asyncio.wait_for(task, timeout=3)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()

    app = FastAPI(
        title="Costco Adjust",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = cfg

    templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
    templates.env.auto_reload = True
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    def require_auth(request: Request) -> None:
        settings: Settings = request.app.state.settings
        if not settings.app_password and not settings.api_key:
            return

        # 1) API key via header (for Home Assistant / scripts)
        if settings.api_key:
            header_key = request.headers.get("X-API-Key", "")
            auth = request.headers.get("Authorization", "")
            bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if (header_key and secrets.compare_digest(header_key, settings.api_key)) or (
                bearer and secrets.compare_digest(bearer, settings.api_key)
            ):
                return

        # 2) HTTP Basic password (username ignored, any username accepted)
        if settings.app_password:
            auth = request.headers.get("Authorization", "")
            if auth.lower().startswith("basic "):
                try:
                    decoded = base64.b64decode(auth[6:].strip()).decode("utf-8")
                    _, _, pwd = decoded.partition(":")
                    if secrets.compare_digest(pwd, settings.app_password):
                        return
                except Exception:
                    pass
            raise HTTPException(
                status_code=401,
                detail="Authentication required",
                headers={"WWW-Authenticate": 'Basic realm="Costco Adjust"'},
            )

        raise HTTPException(status_code=401, detail="Invalid API key")

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; base-uri 'self'; frame-ancestors 'none';"
        )
        return response

    def _base_context(request: Request, active_tab: str, title: str) -> dict[str, Any]:
        settings: Settings = request.app.state.settings
        today = settings.today()
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
            summary = get_dashboard_summary(conn, today, int(prefs["expiring_soon_days"]))
        return {
            "request": request,
            "active_tab": active_tab,
            "page_title": title,
            "version": __version__,
            "today": today.isoformat(),
            "summary": summary,
            "prefs": prefs,
        }

    # ------------------------------------------------------------------
    # PWA / Web UI pages
    # ------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
    def page_adjustments(request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
            recompute_adjustments(conn, today, float(prefs["min_savings_amount"]), settings.now_iso())
            eligible = list_adjustments(conn, ["eligible"], today)
            upcoming = list_adjustments(conn, ["upcoming"], today)
            warehouses = list_warehouses(conn)
            summary = get_dashboard_summary(conn, today, int(prefs["expiring_soon_days"]))
        ctx = {
            "request": request,
            "active_tab": "adjustments",
            "page_title": "Adjustments",
            "version": __version__,
            "today": today.isoformat(),
            "summary": summary,
            "prefs": prefs,
            "eligible": eligible,
            "upcoming": upcoming,
            "warehouses": warehouses,
        }
        return templates.TemplateResponse(request, "adjustments.html", ctx)

    @app.get("/receipts", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
    def page_receipts(request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
            receipts = list_receipts(conn, today)
            warehouses = list_warehouses(conn)
            summary = get_dashboard_summary(conn, today, int(prefs["expiring_soon_days"]))
        ctx = {
            "request": request,
            "active_tab": "receipts",
            "page_title": "Receipts",
            "version": __version__,
            "today": today.isoformat(),
            "summary": summary,
            "prefs": prefs,
            "receipts": receipts,
            "warehouses": warehouses,
            "ocr": detect_ocr_capabilities(settings),
        }
        return templates.TemplateResponse(request, "receipts.html", ctx)

    @app.get("/deals", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
    def page_deals(request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
            deals = list_price_observations(conn)
            health = list_source_health(conn)
            warehouses = list_warehouses(conn)
            summary = get_dashboard_summary(conn, today, int(prefs["expiring_soon_days"]))
        ctx = {
            "request": request,
            "active_tab": "deals",
            "page_title": "Deals & Sources",
            "version": __version__,
            "today": today.isoformat(),
            "summary": summary,
            "prefs": prefs,
            "deals": deals,
            "source_health": health,
            "warehouses": warehouses,
        }
        return templates.TemplateResponse(request, "deals.html", ctx)

    @app.get("/history", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
    def page_history(request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
            adjusted = list_adjustments(conn, ["adjusted"], today, dedupe_best_per_item=False)
            dismissed = list_adjustments(conn, ["dismissed"], today, dedupe_best_per_item=False)
            expired = list_adjustments(conn, ["expired"], today, dedupe_best_per_item=False)
            summary = get_dashboard_summary(conn, today, int(prefs["expiring_soon_days"]))
            analytics = get_spending_analytics(conn, today)
        ctx = {
            "request": request,
            "active_tab": "history",
            "page_title": "History",
            "version": __version__,
            "today": today.isoformat(),
            "summary": summary,
            "analytics": analytics,
            "prefs": prefs,
            "adjusted": adjusted,
            "dismissed": dismissed,
            "expired": expired,
        }
        return templates.TemplateResponse(request, "history.html", ctx)

    @app.get("/settings", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
    def page_settings(request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
            warehouses = list_warehouses(conn)
            health = list_source_health(conn)
            notifications = list_notifications(conn, limit=15)
            summary = get_dashboard_summary(conn, today, int(prefs["expiring_soon_days"]))
            update_status = get_cached_update_status(conn, settings)
        ctx = {
            "request": request,
            "active_tab": "settings",
            "page_title": "Settings",
            "version": __version__,
            "today": today.isoformat(),
            "summary": summary,
            "prefs": prefs,
            "warehouses": warehouses,
            "source_health": health,
            "notifications": notifications,
            "ocr": detect_ocr_capabilities(settings),
            "auth_enabled": bool(settings.app_password or settings.api_key),
            "update_status": update_status,
        }
        return templates.TemplateResponse(request, "settings.html", ctx)

    @app.get("/guide", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
    def page_guide(request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
            summary = get_dashboard_summary(conn, today, int(prefs["expiring_soon_days"]))
        guide_path = BASE_DIR.parent / "docs" / "USER_GUIDE.md"
        ctx = {
            "request": request,
            "active_tab": "guide",
            "page_title": "User Guide",
            "version": __version__,
            "today": today.isoformat(),
            "summary": summary,
            "prefs": prefs,
            "guide_html": load_user_guide_html(guide_path),
        }
        return templates.TemplateResponse(request, "guide.html", ctx)

    @app.get("/manifest.json")
    def pwa_manifest():
        return FileResponse(BASE_DIR / "static" / "manifest.json", media_type="application/manifest+json")

    @app.get("/sw.js")
    def pwa_sw():
        return FileResponse(BASE_DIR / "static" / "sw.js", media_type="application/javascript")

    # ------------------------------------------------------------------
    # Health & Summary API (Home Assistant friendly)
    # ------------------------------------------------------------------

    @app.get("/api/health")
    def api_health(request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            upd = get_cached_update_status(conn, settings)
        return {
            "status": "ok",
            "version": __version__,
            "today": settings.today().isoformat(),
            "ocr": detect_ocr_capabilities(settings),
            "update_available": upd["update_available"],
            "latest_version": upd["latest_version"],
        }

    @app.get("/api/update-status", dependencies=[Depends(require_auth)])
    def api_update_status(request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            return get_cached_update_status(conn, settings)

    @app.post("/api/update-check", dependencies=[Depends(require_auth)])
    async def api_update_check(request: Request):
        settings: Settings = request.app.state.settings

        def _do_check():
            with get_conn(settings.db_path) as conn:
                return check_for_updates(conn, settings, force=True)

        return await asyncio.to_thread(_do_check)

    @app.get("/api/summary", dependencies=[Depends(require_auth)])
    def api_summary(request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
            summary = get_dashboard_summary(conn, today, int(prefs["expiring_soon_days"]))
            eligible = list_adjustments(conn, ["eligible"], today)
        summary["top_items"] = [
            {
                "id": i["id"],
                "item_number": i["item_number"],
                "name": i["display_name"],
                "savings": i["total_savings"],
                "days_left": i["days_left"],
                "warehouse": i["warehouse_label"],
            }
            for i in eligible[:10]
        ]
        return summary

    # ------------------------------------------------------------------
    # Adjustments API
    # ------------------------------------------------------------------

    @app.get("/api/adjustments", dependencies=[Depends(require_auth)])
    def api_list_adjustments(
        request: Request,
        status: str = Query(default="eligible"),
    ):
        allowed = {"eligible", "upcoming", "adjusted", "dismissed", "expired"}
        statuses = [s.strip() for s in status.split(",") if s.strip() in allowed]
        if not statuses:
            raise HTTPException(status_code=400, detail="Invalid status filter.")
        settings: Settings = request.app.state.settings
        today = settings.today()
        dedupe = not any(s in {"adjusted", "dismissed", "expired"} for s in statuses)
        with get_conn(settings.db_path) as conn:
            rows = list_adjustments(conn, statuses, today, dedupe_best_per_item=dedupe)
        return {"items": rows}

    @app.post("/api/adjustments/{adjustment_id}/action", dependencies=[Depends(require_auth)])
    def api_adjustment_action(
        adjustment_id: int,
        payload: AdjustmentActionRequest,
        request: Request,
    ):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            updated = update_adjustment_status(
                conn,
                adjustment_id=adjustment_id,
                action=payload.action,
                actual_refund=payload.actual_refund,
                notes=payload.notes,
                now_iso=settings.now_iso(),
                today=settings.today(),
            )
            if updated is None:
                raise HTTPException(status_code=404, detail="Adjustment not found.")
            push_summary_webhook(conn, settings)
        return {"adjustment": updated}

    # ------------------------------------------------------------------
    # Receipts API
    # ------------------------------------------------------------------

    @app.get("/api/receipts", dependencies=[Depends(require_auth)])
    def api_list_receipts(request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            receipts = list_receipts(conn, settings.today())
        return {"receipts": receipts}

    @app.post("/api/receipts/parse-text", dependencies=[Depends(require_auth)])
    def api_parse_text(payload: PasteTextRequest, request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            warehouses = list_warehouses(conn)
            parsed = parse_receipt_text(payload.text, warehouses, settings.today())
            dup = find_duplicate_receipt(
                conn,
                receipt_number=parsed.get("receipt_number", ""),
                purchase_date=parsed.get("purchase_date", ""),
                warehouse_id=parsed.get("warehouse_id"),
                subtotal=parsed.get("subtotal"),
            )
        parsed["source"] = "paste_text"
        parsed["original_filename"] = ""
        parsed["stored_filename"] = ""
        parsed["file_sha256"] = ""
        parsed["duplicate_receipt"] = dup
        return parsed

    @app.post("/api/receipts/parse-upload", dependencies=[Depends(require_auth)])
    async def api_parse_upload(request: Request, file: UploadFile = File(...)):
        settings: Settings = request.app.state.settings
        orig_name = Path(file.filename or "upload").name
        ext = Path(orig_name).suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXTS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_UPLOAD_EXTS))}",
            )

        raw_bytes = await file.read(settings.max_upload_bytes + 1)
        if len(raw_bytes) > settings.max_upload_bytes:
            raise HTTPException(status_code=413, detail="File exceeds 15 MB upload limit.")
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")

        if ext in EXT_TO_MIME and not is_valid_image_bytes(raw_bytes):
            raise HTTPException(status_code=400, detail="Invalid or corrupted image file.")

        file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        stored_name = f"{uuid.uuid4().hex}{ext}"
        settings.uploads_dir.mkdir(parents=True, exist_ok=True)
        dest_path = safe_resolve_upload(settings.uploads_dir, stored_name)
        if dest_path is None:
            raise HTTPException(status_code=500, detail="Upload destination error.")
        dest_path.write_bytes(raw_bytes)

        with get_conn(settings.db_path) as conn:
            warehouses = list_warehouses(conn)

        warnings: list[str] = []
        if ext == ".json":
            try:
                parsed_list = parse_json_receipts(
                    raw_bytes.decode("utf-8"), warehouses, settings.today()
                )
            except Exception as exc:
                remove_uploaded_file(settings.uploads_dir, stored_name)
                raise HTTPException(status_code=400, detail=f"Invalid JSON receipt: {exc}")
            remove_uploaded_file(settings.uploads_dir, stored_name)
            stored_name = ""
            if len(parsed_list) > 500:
                raise HTTPException(
                    status_code=400,
                    detail="Too many receipts in one JSON file (max 500 per import).",
                )
            if len(parsed_list) > 1:
                preview_rows: list[dict[str, Any]] = []
                new_count = 0
                dup_count = 0
                empty_count = 0
                seen_nums: set[str] = set()
                seen_keys: set[tuple[str, int | None, float]] = set()
                with get_conn(settings.db_path) as conn:
                    for item in parsed_list:
                        sub = item.get("subtotal")
                        if sub is None:
                            sub = round(
                                sum(
                                    max(0.0, float(it["unit_price_paid"]) - float(it["instant_savings_applied"])) * float(it["qty"])
                                    for it in item.get("items", [])
                                ),
                                2,
                            )
                        rnum = str(item.get("receipt_number") or "").strip()
                        rkey = (str(item.get("purchase_date") or ""), item.get("warehouse_id"), round(float(sub), 2))
                        dup = None
                        if item.get("items"):
                            dup = find_duplicate_receipt(
                                conn,
                                receipt_number=rnum,
                                purchase_date=item.get("purchase_date", ""),
                                warehouse_id=item.get("warehouse_id"),
                                subtotal=float(sub),
                            )
                            if dup is None and ((rnum and rnum in seen_nums) or (float(sub) > 0 and rkey in seen_keys)):
                                dup = {"id": None, "match_reason": "in same file"}
                        if not item.get("items"):
                            empty_count += 1
                        elif dup is not None:
                            dup_count += 1
                        else:
                            new_count += 1
                            if rnum:
                                seen_nums.add(rnum)
                            if float(sub) > 0:
                                seen_keys.add(rkey)
                        preview_rows.append(
                            {
                                "purchase_date": item["purchase_date"],
                                "warehouse_label": item["warehouse_label"],
                                "channel": item["channel"],
                                "receipt_number": item["receipt_number"],
                                "subtotal": float(sub),
                                "item_count": len(item.get("items", [])),
                                "duplicate_receipt": dup,
                            }
                        )
                return {
                    "bulk": True,
                    "source": "json_import",
                    "original_filename": orig_name,
                    "receipt_count": len(parsed_list),
                    "new_count": new_count,
                    "duplicate_count": dup_count,
                    "empty_count": empty_count,
                    "receipts": preview_rows,
                }
            parsed = parsed_list[0]
            parsed["source"] = "json_import"
        elif ext == ".txt":
            text = raw_bytes.decode("utf-8", errors="replace")
            parsed = parse_receipt_text(text, warehouses, settings.today())
            parsed["source"] = "paste_text"
            remove_uploaded_file(settings.uploads_dir, stored_name)
            stored_name = ""
        elif ext == ".pdf":
            text, pdf_warnings = extract_text_from_pdf(dest_path)
            warnings.extend(pdf_warnings)
            parsed = parse_receipt_text(text, warehouses, settings.today())
            parsed["source"] = "upload_pdf"
            parsed["warnings"] = warnings + parsed.get("warnings", [])
        else:
            # Image screenshot/photo: try local Tesseract, then optional Vision AI
            text, ocr_warnings = extract_text_from_image(dest_path)
            warnings.extend(ocr_warnings)
            vision_data, vision_err = (None, None)
            if not text.strip():
                vision_data, vision_err = parse_with_vision_ai(
                    dest_path, EXT_TO_MIME[ext], settings
                )
                if vision_err:
                    warnings.append(vision_err)

            if vision_data is not None:
                parsed = parse_json_receipt(
                    json.dumps(vision_data), warehouses, settings.today()
                )
                parsed["warnings"] = []
                parsed["source"] = "upload_image"
            else:
                parsed = parse_receipt_text(text, warehouses, settings.today())
                parsed["source"] = "upload_image"
                parsed["warnings"] = warnings + parsed.get("warnings", [])

        parsed["original_filename"] = orig_name
        parsed["stored_filename"] = stored_name
        parsed["file_sha256"] = file_sha256
        with get_conn(settings.db_path) as conn:
            dup = find_duplicate_receipt(
                conn,
                file_sha256=file_sha256,
                receipt_number=parsed.get("receipt_number", ""),
                purchase_date=parsed.get("purchase_date", ""),
                warehouse_id=parsed.get("warehouse_id"),
                subtotal=parsed.get("subtotal"),
            )
        parsed["duplicate_receipt"] = dup
        return parsed

    @app.post("/api/receipts", dependencies=[Depends(require_auth)])
    def api_create_receipt(payload: ReceiptCreateRequest, request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        now_iso = settings.now_iso()
        # Ensure stored_filename, if passed, cannot traverse outside uploads dir
        if payload.stored_filename and safe_resolve_upload(settings.uploads_dir, payload.stored_filename) is None:
            raise HTTPException(status_code=400, detail="Invalid stored_filename.")

        with get_conn(settings.db_path) as conn:
            if not payload.allow_duplicate:
                computed_sub = payload.subtotal
                if computed_sub is None:
                    computed_sub = round(
                        sum(
                            max(0.0, it.unit_price_paid - it.instant_savings_applied) * it.qty
                            for it in payload.items
                        ),
                        2,
                    )
                dup = find_duplicate_receipt(
                    conn,
                    file_sha256=payload.file_sha256,
                    receipt_number=payload.receipt_number,
                    purchase_date=payload.purchase_date,
                    warehouse_id=payload.warehouse_id,
                    subtotal=computed_sub,
                )
                if dup is not None:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"Possible duplicate of saved receipt #{dup['id']} "
                            f"({dup['purchase_date']} · {dup['warehouse_label'] or 'Warehouse'}, matched by {dup['match_reason']}). "
                            "Check 'Save anyway' if intentional."
                        ),
                    )
            prefs = get_prefs(conn, settings)
            retention_days = int(prefs["raw_file_retention_days"])
            receipt = create_receipt(
                conn,
                payload,
                window_days=int(prefs["adjustment_window_days"]),
                retention_days=retention_days,
                today=today,
                now_iso=now_iso,
            )
            if payload.stored_filename and retention_days == 0:
                remove_uploaded_file(settings.uploads_dir, payload.stored_filename)
                conn.execute(
                    "UPDATE receipts SET stored_filename = '', raw_file_expires_at = NULL WHERE id = ?",
                    (receipt["id"],),
                )
                receipt["stored_filename"] = ""

            match_stats = recompute_adjustments(
                conn, today, float(prefs["min_savings_amount"]), now_iso
            )
            push_summary_webhook(conn, settings)
        return {"receipt": receipt, "matcher": match_stats}

    @app.post("/api/receipts/import", dependencies=[Depends(require_auth)])
    async def api_import_json_receipt(
        request: Request,
        allow_duplicates: bool = Query(default=False),
    ):
        """Browser-extension and bulk JSON receipt import endpoint."""
        settings: Settings = request.app.state.settings
        raw_bytes = await request.body()
        if len(raw_bytes) > settings.max_upload_bytes:
            raise HTTPException(status_code=413, detail="JSON payload exceeds 15 MB limit.")
        today = settings.today()
        now_iso = settings.now_iso()
        with get_conn(settings.db_path) as conn:
            warehouses = list_warehouses(conn)
            try:
                parsed_list = parse_json_receipts(
                    raw_bytes.decode("utf-8"), warehouses, today
                )
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid receipt JSON: {exc}")
            if len(parsed_list) > 500:
                raise HTTPException(
                    status_code=400,
                    detail="Too many receipts in one JSON import (max 500 per import).",
                )

            prefs = get_prefs(conn, settings)
            window_days = int(prefs["adjustment_window_days"])
            retention_days = int(prefs["raw_file_retention_days"])

            if len(parsed_list) == 1:
                parsed = parsed_list[0]
                if not parsed["items"]:
                    raise HTTPException(status_code=400, detail="No valid items found in JSON.")
                computed_sub = parsed["subtotal"]
                if computed_sub is None:
                    computed_sub = round(
                        sum(
                            max(0.0, float(it["unit_price_paid"]) - float(it["instant_savings_applied"])) * float(it["qty"])
                            for it in parsed["items"]
                        ),
                        2,
                    )
                if not allow_duplicates:
                    dup = find_duplicate_receipt(
                        conn,
                        receipt_number=parsed["receipt_number"],
                        purchase_date=parsed["purchase_date"],
                        warehouse_id=parsed["warehouse_id"],
                        subtotal=float(computed_sub),
                    )
                    if dup is not None:
                        raise HTTPException(
                            status_code=409,
                            detail=(
                                f"Possible duplicate of saved receipt #{dup['id']} "
                                f"({dup['purchase_date']} · {dup['warehouse_label'] or 'Warehouse'}, matched by {dup['match_reason']})."
                            ),
                        )
                payload = ReceiptCreateRequest(
                    receipt_number=parsed["receipt_number"],
                    purchase_date=parsed["purchase_date"],
                    warehouse_id=parsed["warehouse_id"],
                    warehouse_label=parsed["warehouse_label"],
                    channel=parsed["channel"],
                    source="json_import",
                    raw_text=parsed["raw_text"],
                    subtotal=computed_sub,
                    items=parsed["items"],
                )
                receipt = create_receipt(
                    conn,
                    payload,
                    window_days=window_days,
                    retention_days=retention_days,
                    today=today,
                    now_iso=now_iso,
                )
                match_stats = recompute_adjustments(
                    conn, today, float(prefs["min_savings_amount"]), now_iso
                )
                push_summary_webhook(conn, settings)
                return {
                    "receipt": receipt,
                    "matcher": match_stats,
                    "imported_count": 1,
                    "skipped_duplicate_count": 0,
                    "skipped_empty_count": 0,
                }

            imported: list[dict[str, Any]] = []
            skipped: list[dict[str, Any]] = []
            skipped_dup = 0
            skipped_empty = 0

            for parsed in parsed_list:
                if not parsed["items"]:
                    skipped_empty += 1
                    skipped.append(
                        {
                            "purchase_date": parsed["purchase_date"],
                            "receipt_number": parsed["receipt_number"],
                            "reason": "no_items",
                        }
                    )
                    continue
                computed_sub = parsed["subtotal"]
                if computed_sub is None:
                    computed_sub = round(
                        sum(
                            max(0.0, float(it["unit_price_paid"]) - float(it["instant_savings_applied"])) * float(it["qty"])
                            for it in parsed["items"]
                        ),
                        2,
                    )
                if not allow_duplicates:
                    dup = find_duplicate_receipt(
                        conn,
                        receipt_number=parsed["receipt_number"],
                        purchase_date=parsed["purchase_date"],
                        warehouse_id=parsed["warehouse_id"],
                        subtotal=float(computed_sub),
                    )
                    if dup is not None:
                        skipped_dup += 1
                        skipped.append(
                            {
                                "purchase_date": parsed["purchase_date"],
                                "receipt_number": parsed["receipt_number"],
                                "reason": f"duplicate ({dup['match_reason']})",
                            }
                        )
                        continue
                payload = ReceiptCreateRequest(
                    receipt_number=parsed["receipt_number"],
                    purchase_date=parsed["purchase_date"],
                    warehouse_id=parsed["warehouse_id"],
                    warehouse_label=parsed["warehouse_label"],
                    channel=parsed["channel"],
                    source="json_import",
                    raw_text=parsed["raw_text"],
                    subtotal=computed_sub,
                    items=parsed["items"],
                )
                receipt = create_receipt(
                    conn,
                    payload,
                    window_days=window_days,
                    retention_days=retention_days,
                    today=today,
                    now_iso=now_iso,
                )
                imported.append(receipt)

            match_stats = recompute_adjustments(
                conn, today, float(prefs["min_savings_amount"]), now_iso
            )
            if imported:
                push_summary_webhook(conn, settings)

        return {
            "bulk": True,
            "imported_count": len(imported),
            "skipped_duplicate_count": skipped_dup,
            "skipped_empty_count": skipped_empty,
            "receipts": imported,
            "skipped": skipped,
            "matcher": match_stats,
        }

    @app.get("/api/receipts/file/{filename}", dependencies=[Depends(require_auth)])
    def api_get_receipt_file(filename: str, request: Request):
        settings: Settings = request.app.state.settings
        target = safe_resolve_upload(settings.uploads_dir, filename)
        if target is None or not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="Receipt file not found or expired.")
        return FileResponse(target)

    @app.delete("/api/receipts/{receipt_id}", dependencies=[Depends(require_auth)])
    def api_delete_receipt(receipt_id: int, request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            stored = delete_receipt(conn, receipt_id)
            if stored is None:
                raise HTTPException(status_code=404, detail="Receipt not found.")
        if stored:
            remove_uploaded_file(settings.uploads_dir, stored)
        return {"deleted": True}

    @app.put("/api/receipts/{receipt_id}", dependencies=[Depends(require_auth)])
    def api_update_receipt(
        receipt_id: int,
        payload: ReceiptUpdateRequest,
        request: Request,
    ):
        settings: Settings = request.app.state.settings
        today = settings.today()
        now_iso = settings.now_iso()
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
            updated = update_receipt(
                conn, receipt_id, payload, int(prefs["adjustment_window_days"])
            )
            if updated is None:
                raise HTTPException(status_code=404, detail="Receipt not found.")
            match_stats = recompute_adjustments(
                conn, today, float(prefs["min_savings_amount"]), now_iso
            )
            push_summary_webhook(conn, settings)
        return {"receipt": updated, "matcher": match_stats}

    @app.post("/api/receipts/{receipt_id}/items", dependencies=[Depends(require_auth)])
    def api_add_receipt_item(
        receipt_id: int,
        payload: ReceiptItemInput,
        request: Request,
    ):
        settings: Settings = request.app.state.settings
        today = settings.today()
        now_iso = settings.now_iso()
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
            item = add_receipt_item(
                conn, receipt_id, payload, int(prefs["adjustment_window_days"]), now_iso
            )
            if item is None:
                raise HTTPException(status_code=404, detail="Receipt not found.")
            match_stats = recompute_adjustments(
                conn, today, float(prefs["min_savings_amount"]), now_iso
            )
            push_summary_webhook(conn, settings)
        return {"item": item, "matcher": match_stats}

    @app.delete("/api/receipt-items/{item_id}", dependencies=[Depends(require_auth)])
    def api_delete_receipt_item(item_id: int, request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        now_iso = settings.now_iso()
        with get_conn(settings.db_path) as conn:
            deleted = delete_receipt_item(conn, item_id)
            if not deleted:
                raise HTTPException(status_code=404, detail="Receipt item not found.")
            prefs = get_prefs(conn, settings)
            match_stats = recompute_adjustments(
                conn, today, float(prefs["min_savings_amount"]), now_iso
            )
            push_summary_webhook(conn, settings)
        return {"deleted": True, "matcher": match_stats}

    @app.put("/api/receipt-items/{item_id}", dependencies=[Depends(require_auth)])
    def api_update_receipt_item(
        item_id: int,
        payload: ReceiptItemUpdateRequest,
        request: Request,
    ):
        settings: Settings = request.app.state.settings
        today = settings.today()
        now_iso = settings.now_iso()
        with get_conn(settings.db_path) as conn:
            updated = update_receipt_item(conn, item_id, payload)
            if updated is None:
                raise HTTPException(status_code=404, detail="Receipt item not found.")
            prefs = get_prefs(conn, settings)
            match_stats = recompute_adjustments(
                conn, today, float(prefs["min_savings_amount"]), now_iso
            )
            push_summary_webhook(conn, settings)
        return {"item": updated, "matcher": match_stats}

    @app.put("/api/deals/{observation_id}", dependencies=[Depends(require_auth)])
    def api_update_deal(
        observation_id: int,
        payload: DealUpdateRequest,
        request: Request,
    ):
        settings: Settings = request.app.state.settings
        today = settings.today()
        now_iso = settings.now_iso()
        with get_conn(settings.db_path) as conn:
            try:
                updated = update_price_observation(conn, observation_id, payload, now_iso)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            if updated is None:
                raise HTTPException(status_code=404, detail="Deal not found.")
            prefs = get_prefs(conn, settings)
            match_stats = recompute_adjustments(
                conn, today, float(prefs["min_savings_amount"]), now_iso
            )
            push_summary_webhook(conn, settings)
        return {"deal": updated, "matcher": match_stats}

    @app.get("/api/backup/db", dependencies=[Depends(require_auth)])
    def api_backup_db(request: Request):
        """Stream a consistent online SQLite backup snapshot of the database."""
        settings: Settings = request.app.state.settings
        today_str = settings.today().isoformat()
        fd, tmp_path = tempfile.mkstemp(prefix="costco-adjust-backup-", suffix=".db")
        os.close(fd)
        try:
            with sqlite3.connect(str(settings.db_path), timeout=15) as src_conn:
                with sqlite3.connect(tmp_path) as dst_conn:
                    src_conn.backup(dst_conn)
        except Exception as exc:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise HTTPException(status_code=500, detail=f"Backup failed: {exc}")

        def _cleanup(path: str) -> None:
            try:
                os.unlink(path)
            except OSError:
                pass

        return FileResponse(
            tmp_path,
            media_type="application/octet-stream",
            filename=f"costco-adjust-backup-{today_str}.db",
            background=BackgroundTask(_cleanup, tmp_path),
        )

    # ------------------------------------------------------------------
    # Deals / Promo Observations API
    # ------------------------------------------------------------------

    @app.get("/api/deals", dependencies=[Depends(require_auth)])
    def api_list_deals(request: Request, active_only: bool = False):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            deals = list_price_observations(conn, active_only=active_only, today=settings.today())
            health = list_source_health(conn)
        return {"deals": deals, "source_health": health}

    @app.post("/api/deals", dependencies=[Depends(require_auth)])
    def api_create_deal(payload: DealCreateRequest, request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        now_iso = settings.now_iso()
        with get_conn(settings.db_path) as conn:
            try:
                deal = upsert_price_observation(conn, payload, now_iso)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            prefs = get_prefs(conn, settings)
            match_stats = recompute_adjustments(
                conn, today, float(prefs["min_savings_amount"]), now_iso
            )
        return {"deal": deal, "matcher": match_stats}

    @app.post("/api/deals/import-text", dependencies=[Depends(require_auth)])
    def api_import_deals_text(payload: DealImportTextRequest, request: Request):
        settings: Settings = request.app.state.settings
        today = settings.today()
        now_iso = settings.now_iso()
        deals, warnings = parse_deals_text(
            payload.text,
            today=today,
            source=payload.source,
            promo_start=payload.promo_start,
            promo_end=payload.promo_end,
            warehouse_code=payload.warehouse_code,
        )
        saved = 0
        with get_conn(settings.db_path) as conn:
            for d in deals:
                upsert_price_observation(conn, d, now_iso)
                saved += 1
            prefs = get_prefs(conn, settings)
            match_stats = recompute_adjustments(
                conn, today, float(prefs["min_savings_amount"]), now_iso
            )
        return {"imported": saved, "warnings": warnings, "matcher": match_stats}

    @app.delete("/api/deals/{deal_id}", dependencies=[Depends(require_auth)])
    def api_delete_deal(deal_id: int, request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            if not delete_price_observation(conn, deal_id):
                raise HTTPException(status_code=404, detail="Deal not found.")
        return {"deleted": True}

    # ------------------------------------------------------------------
    # Sync, Warehouses, Settings, Notifications, Export
    # ------------------------------------------------------------------

    @app.post("/api/sync", dependencies=[Depends(require_auth)])
    async def api_sync_now(request: Request):
        settings: Settings = request.app.state.settings
        result = await asyncio.to_thread(run_sync_cycle, settings)
        return result

    @app.get("/api/warehouses", dependencies=[Depends(require_auth)])
    def api_list_warehouses(request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            return {"warehouses": list_warehouses(conn)}

    @app.post("/api/warehouses", dependencies=[Depends(require_auth)])
    def api_create_warehouse(payload: WarehouseCreateRequest, request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            wh = create_warehouse(conn, payload, settings.now_iso())
        return {"warehouse": wh}

    @app.post("/api/warehouses/{warehouse_id}/primary", dependencies=[Depends(require_auth)])
    def api_set_primary_warehouse(warehouse_id: int, request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            if not set_primary_warehouse(conn, warehouse_id):
                raise HTTPException(status_code=404, detail="Warehouse not found.")
        return {"ok": True}

    @app.delete("/api/warehouses/{warehouse_id}", dependencies=[Depends(require_auth)])
    def api_delete_warehouse(warehouse_id: int, request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            if not delete_warehouse(conn, warehouse_id):
                raise HTTPException(status_code=404, detail="Warehouse not found.")
        return {"deleted": True}

    @app.get("/api/settings", dependencies=[Depends(require_auth)])
    def api_get_settings(request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            prefs = get_prefs(conn, settings)
        return {"settings": prefs, "ocr": detect_ocr_capabilities(settings)}

    @app.put("/api/settings", dependencies=[Depends(require_auth)])
    def api_update_settings(payload: SettingsUpdateRequest, request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            save_prefs(conn, payload.model_dump(), settings.now_iso())
            recompute_adjustments(
                conn, settings.today(), payload.min_savings_amount, settings.now_iso()
            )
            cleanup_expired_files(conn, settings.uploads_dir, settings.today())
            prefs = get_prefs(conn, settings)
        return {"settings": prefs}

    @app.post("/api/notifications/test", dependencies=[Depends(require_auth)])
    def api_test_notification(request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            results = send_notification(
                conn,
                settings,
                event_type="test",
                title="Costco Adjust — Test Alert",
                body="Notifications are connected! Eligible price adjustments will appear here.",
                payload={"count": 0, "total_savings": 0.0},
            )
        return {"results": results}

    @app.get("/api/history/export.csv", dependencies=[Depends(require_auth)])
    def api_export_history_csv(request: Request):
        settings: Settings = request.app.state.settings
        with get_conn(settings.db_path) as conn:
            rows = list_adjustments(
                conn, ["adjusted", "eligible", "upcoming", "dismissed", "expired"], settings.today(), False
            )
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "status",
                "item_number",
                "item_name",
                "purchase_date",
                "warehouse",
                "qty",
                "unit_price_paid",
                "instant_savings_applied",
                "estimated_sale_price",
                "total_savings",
                "actual_refund",
                "expires_on",
                "adjusted_at",
                "deal_source",
                "notes",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    _csv_safe(r["status"]),
                    _csv_safe(r["item_number"]),
                    _csv_safe(r["display_name"]),
                    _csv_safe(r["purchase_date"]),
                    _csv_safe(r["warehouse_label"]),
                    r["qty"],
                    f"{r['unit_price_paid']:.2f}",
                    f"{r['instant_savings_applied']:.2f}",
                    "" if r["estimated_sale_price"] is None else f"{r['estimated_sale_price']:.2f}",
                    f"{r['total_savings']:.2f}",
                    "" if r["actual_refund"] is None else f"{r['actual_refund']:.2f}",
                    _csv_safe(r["expires_on"]),
                    _csv_safe(r.get("adjusted_at") or ""),
                    _csv_safe(r["deal_source"]),
                    _csv_safe(r.get("notes") or ""),
                ]
            )
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="costco-adjustments-history.csv"'},
        )

    return app


app = create_app()
