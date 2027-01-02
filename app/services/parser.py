"""Costco receipt parsing service (text, PDF, local OCR, JSON, optional Vision AI)."""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
from pypdf import PdfReader

from app.config import Settings
from app.models import normalize_item_number

# Common Costco receipt line endings (single-character alphanumeric tax codes like Y, N, A, B, E, F, T, 1, 2)
_TAX_SUFFIX = r"(?:\s+[A-Z0-9])?\s*$"

# Currency amount allowing optional thousands commas (e.g. 4.99, 1099.98, 1,099.98)
_AMOUNT_PAT = r"(?:\d{1,3}(?:,\d{3})+|\d{1,6})\.\d{2}"


def _parse_amount(raw: str) -> float:
    return float(raw.replace(",", ""))


# Line like:  1234567 HUGGIES PLUS 4   49.99 N
# or:         E       782796 ***KSWTR40PK  11.97 N
# or:         E       4899   MANDARINS      4.99 Y
# or:         3 E     545345 KS PISTACHIO   16.99 J   (minor paper-crease noise before E/F)
# Also accepts common OCR-confused leading item chars (OoBbIlSsGg -> digits)
_ITEM_LINE_RE = re.compile(
    rf"^\s*(?:(?:(?:[^\w\s]{{1,5}}\s+){{1,3}}|[0-9]\s+)?[EF]\s+)?(?P<item>[\dOoBbIlSsGg]{{4,8}})\s+(?P<desc>[A-Za-z0-9*][^\n]{{1,65}}?)\s+\$?(?P<price>{_AMOUNT_PAT})(?P<minus>-?)"
    + _TAX_SUFFIX
)

_OCR_DIGIT_MAP = str.maketrans("OoBbIlSsGg", "0088115599")


def _repair_ocr_item_number(raw: str) -> str | None:
    """Fix common OCR digit confusions (O->0, B->8, I/l->1, S->5, g->9) in item tokens."""
    fixed = raw.strip().translate(_OCR_DIGIT_MAP)
    if fixed.isdigit() and 4 <= len(fixed) <= 8:
        return fixed
    return None

# Line with discount / TPD cross-reference:
#   345678 /1234567        10.00-
#   405775 / 4899           1.50-
#   TPD/1234567             4.00-
#   TPD/HUGGIES             5.00-
#   0000345678 / 1234567   -10.00
_DISCOUNT_REF_RE = re.compile(
    rf"(?:/\s*(?P<ref>\d{{4,8}})|\bTPD\s*/\s*(?P<tpd_label>[A-Za-z0-9]+)|INSTANT\s+SAVINGS|MFR\s+CPN).*?\$?(?P<lead>-?)(?P<amt>{_AMOUNT_PAT})(?P<trail>-?)",
    re.IGNORECASE,
)

# Standalone quantity multiplier line that may precede or follow an item:
#   2 @ 12.99  25.98   OR   3 @ $9.99
_QTY_LINE_RE = re.compile(
    rf"^\s*(?P<qty>\d{{1,3}})\s*@\s*\$?(?P<unit>{_AMOUNT_PAT})(?:\s+\$?(?P<total>{_AMOUNT_PAT}))?",
    re.IGNORECASE,
)

# Receipt date formats
_DATE_PATTERNS = [
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "ymd"),
    # Real Costco footers can glue the time to the year: "12/05/202618:44"
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})(?=\d{2}:\d{2}|\b)"), "mdy4"),
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2})\b"), "mdy2"),
    (
        re.compile(
            r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2}),?\s+(\d{4})\b",
            re.IGNORECASE,
        ),
        "word",
    ),
]

_WAREHOUSE_NUM_RE = re.compile(
    r"(?:warehouse|whse|costco\s*#|location)\s*#?\s*(\d{2,5})", re.IGNORECASE
)
_RECEIPT_NUM_RE = re.compile(
    r"(?:receipt|order|transaction|trans)\s*(?:number|no\.?|#)?\s*[:#]?\s*([A-Z0-9-]{6,28})",
    re.IGNORECASE,
)
_BARCODE_RE = re.compile(r"^\s*(\d{18,24})\s*$", re.MULTILINE)
# Allow minor OCR clipping of "SUBTOTAL" (e.g. "SUBTO' 86.94")
_SUBTOTAL_RE = re.compile(rf"\bSUBTO[A-Z'’`]{{0,5}}\s+\$?({_AMOUNT_PAT})", re.IGNORECASE)
_ITEMS_SOLD_RE = re.compile(
    r"\b(?:TOTAL\s+NUMBER\s+OF\s+)?ITEMS\s+SOLD\s*[:=]?\s*(\d{1,3})\b",
    re.IGNORECASE,
)

_IGNORE_DESC_KEYWORDS = (
    "SUBTOTAL",
    "TOTAL",
    "TAX",
    "VISA",
    "MASTERCARD",
    "CHANGE",
    "AMOUNT",
    "CASH",
    "DEBIT",
    "APPROVED",
    "REF#",
    "AUTH",
    "MEMBER",
    "ITEMS SOLD",
    "BALANCE",
)


def detect_ocr_capabilities(settings: Settings) -> dict[str, Any]:
    tesseract_path = shutil.which("tesseract")
    pdftotext_path = shutil.which("pdftotext")
    vision_enabled = bool(
        settings.vision_provider.lower() in {"gemini", "openai"} and settings.vision_api_key
    )
    return {
        "tesseract_available": bool(tesseract_path),
        "tesseract_path": tesseract_path or "",
        "pdftotext_available": bool(pdftotext_path),
        "pypdf_available": True,
        "vision_enabled": vision_enabled,
        "vision_provider": settings.vision_provider.lower() if vision_enabled else "none",
    }


def extract_date(text: str, fallback: date) -> str:
    for pattern, kind in _DATE_PATTERNS:
        for match in pattern.finditer(text):
            try:
                if kind == "ymd":
                    y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
                    dt = date(y, m, d)
                elif kind == "mdy4":
                    m, d, y = int(match.group(1)), int(match.group(2)), int(match.group(3))
                    dt = date(y, m, d)
                elif kind == "mdy2":
                    m, d, y = int(match.group(1)), int(match.group(2)), int(match.group(3)) + 2000
                    dt = date(y, m, d)
                else:
                    raw = f"{match.group(1)[:3]} {match.group(2)} {match.group(3)}"
                    dt = datetime.strptime(raw, "%b %d %Y").date()
                if 2018 <= dt.year <= fallback.year + 1:
                    return dt.isoformat()
            except ValueError:
                continue
    return fallback.isoformat()


def match_warehouse(text: str, warehouses: list[dict[str, Any]]) -> tuple[int | None, str]:
    text_lower = text.lower()
    # Explicit warehouse number first
    for m in _WAREHOUSE_NUM_RE.finditer(text):
        code = m.group(1).lstrip("0") or m.group(1)
        for wh in warehouses:
            if wh["code"].lstrip("0") == code:
                return int(wh["id"]), f"#{wh['code']} {wh['name']}"

    # Match by street / name fragment
    for wh in warehouses:
        if wh["name"].lower() in text_lower:
            return int(wh["id"]), f"#{wh['code']} {wh['name']}"
        street_part = wh.get("address", "").split(",")[0].strip().lower()
        street_words = [w for w in street_part.split() if len(w) >= 4 and not w.isdigit()]
        if street_words and any(w in text_lower for w in street_words):
            return int(wh["id"]), f"#{wh['code']} {wh['name']}"
        if re.search(rf"#\s*{re.escape(wh['code'])}\b", text):
            return int(wh["id"]), f"#{wh['code']} {wh['name']}"

    # Default to primary warehouse if present
    for wh in warehouses:
        if wh.get("is_primary"):
            return int(wh["id"]), f"#{wh['code']} {wh['name']}"
    return None, ""


def _prettify_name(raw_desc: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw_desc).strip(" -*.")
    # Preserve common uppercase abbreviations while making receipt caps readable
    return cleaned.title() if cleaned.isupper() else cleaned


def parse_receipt_text(
    text: str,
    warehouses: list[dict[str, Any]],
    fallback_date: date,
) -> dict[str, Any]:
    """Parse Costco app or thermal receipt text into structured editable data."""
    warnings: list[str] = []
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]

    channel = "online" if re.search(r"costco\.com|online\s+order|shipped\s+to", text, re.I) else "warehouse"
    purchase_date = extract_date(text, fallback_date)
    warehouse_id, warehouse_label = match_warehouse(text, warehouses)
    if channel == "online":
        warehouse_id = None
        warehouse_label = "Costco.com (Online)"

    receipt_number = ""
    rm = _RECEIPT_NUM_RE.search(text)
    if rm:
        receipt_number = rm.group(1)
    else:
        bm = _BARCODE_RE.search(text)
        if bm:
            receipt_number = bm.group(1)

    subtotal: float | None = None
    sm = _SUBTOTAL_RE.search(text)
    if sm:
        subtotal = _parse_amount(sm.group(1))

    items_sold: int | None = None
    ism = _ITEMS_SOLD_RE.search(text)
    if ism:
        val = int(ism.group(1))
        if 1 <= val <= 500:
            items_sold = val

    items: list[dict[str, Any]] = []
    items_by_number: dict[str, list[dict[str, Any]]] = {}
    pending_qty: tuple[float, float] | None = None

    for line in lines:
        upper = line.upper()

        # Skip pure totals/payment headers
        if any(k in upper for k in ("SUBTOTAL", "TOTAL TAX", "AMOUNT DUE", "APPROVED", "ITEMS SOLD")):
            continue

        # Check discount/TPD/instant-savings line first (e.g. "345678 /1234567 10.00-" or "TPD/HUGGIES 5.00-")
        # Skip receipt-wide summary lines like "INSTANT SAVINGS $9.70" (no minus sign and no item/TPD ref)
        dm = _DISCOUNT_REF_RE.search(line)
        if dm and (
            dm.group("lead") == "-"
            or dm.group("trail") == "-"
            or bool(dm.group("ref"))
            or bool(dm.group("tpd_label"))
        ):
            disc = round(_parse_amount(dm.group("amt")), 2)
            ref = normalize_item_number(dm.group("ref") or "")
            tpd_label = (dm.group("tpd_label") or "").strip().lower()
            # "TPD/1234567" (numeric reference) is captured into tpd_label by the
            # regex alternation; treat digit-only labels as item-number references.
            if not ref and tpd_label.isdigit() and 4 <= len(tpd_label) <= 12:
                ref = normalize_item_number(tpd_label)
                tpd_label = ""
            target_item: dict[str, Any] | None = None
            if ref and ref in items_by_number:
                target_item = items_by_number[ref][-1]
            elif tpd_label and len(tpd_label) >= 3:
                for cand in reversed(items):
                    if tpd_label in (cand["raw_description"] or "").lower():
                        target_item = cand
                        break
            if target_item is None and ref:
                warnings.append(
                    f"Discount of ${disc:.2f} references item #{ref}, which was not found on the receipt."
                )
                continue
            if target_item is None and items:
                target_item = items[-1]
            if target_item is not None and disc > 0:
                per_unit_disc = round(disc / max(target_item["qty"], 1.0), 2)
                target_item["instant_savings_applied"] = round(
                    target_item["instant_savings_applied"] + per_unit_disc, 2
                )
            continue

        # Check quantity multiplier line ("2 @ 12.99  25.98")
        qm = _QTY_LINE_RE.match(line)
        if qm:
            qty_val = float(qm.group("qty"))
            unit_val = _parse_amount(qm.group("unit"))
            pending_qty = (qty_val, unit_val)
            continue

        # Check standard item line ("1234567  HUGGIES PLUS 4   49.99 N")
        im = _ITEM_LINE_RE.match(line)
        if not im:
            continue

        desc = im.group("desc").strip()
        if any(desc.upper().startswith(k) for k in _IGNORE_DESC_KEYWORDS):
            continue

        item_num = _repair_ocr_item_number(im.group("item"))
        if not item_num:
            continue
        raw_price = round(_parse_amount(im.group("price")), 2)
        is_negative = im.group("minus") == "-"

        if is_negative:
            if items:
                per_unit_disc = round(raw_price / max(items[-1]["qty"], 1.0), 2)
                items[-1]["instant_savings_applied"] = round(
                    items[-1]["instant_savings_applied"] + per_unit_disc, 2
                )
            continue

        qty = 1.0
        unit_price = raw_price
        if pending_qty is not None:
            p_qty, p_unit = pending_qty
            # Sanity guard: reject bogus multipliers if line_total / qty doesn't match unit price cleanly
            if p_qty > 1 and abs(p_qty * p_unit - raw_price) < 0.05 and abs(raw_price / p_qty - round(raw_price / p_qty, 2)) <= 0.005:
                qty = p_qty
                unit_price = p_unit
            pending_qty = None

        entry = {
            "item_number": item_num,
            "raw_description": desc,
            "clean_name": _prettify_name(desc),
            "qty": qty,
            "unit_price_paid": unit_price,
            "instant_savings_applied": 0.0,
        }
        items.append(entry)
        items_by_number.setdefault(item_num, []).append(entry)

    if not items:
        warnings.append(
            "No line items were automatically recognized. You can add items manually below or paste cleaner receipt text."
        )
    else:
        if subtotal is not None:
            parsed_sum = round(
                sum(
                    max(0.0, it["unit_price_paid"] - it["instant_savings_applied"]) * it["qty"]
                    for it in items
                ),
                2,
            )
            diff = round(subtotal - parsed_sum, 2)
            if abs(diff) > 0.05:
                warnings.append(
                    f"Parsed items sum to ${parsed_sum:.2f}, but the receipt subtotal is ${subtotal:.2f} "
                    f"(difference: ${abs(diff):.2f}). Check for a missed line item or misread digit before saving."
                )
        if items_sold is not None:
            parsed_qty = sum(float(it["qty"]) for it in items)
            if abs(parsed_qty - items_sold) > 0.01:
                qty_label = str(int(parsed_qty)) if parsed_qty == int(parsed_qty) else f"{parsed_qty:.1f}"
                warnings.append(
                    f"Parsed {qty_label} item(s), but the receipt says {items_sold} items sold. "
                    "Check for a missed line item or quantity before saving."
                )

    return {
        "receipt_number": receipt_number,
        "purchase_date": purchase_date,
        "warehouse_id": warehouse_id,
        "warehouse_label": warehouse_label,
        "channel": channel,
        "subtotal": subtotal,
        "items_sold": items_sold,
        "raw_text": text,
        "items": items,
        "warnings": warnings,
    }


def extract_text_from_pdf(file_path: Path) -> tuple[str, list[str]]:
    import tempfile

    warnings: list[str] = []
    text = ""

    # Prefer pdftotext -layout first to preserve multi-column receipt alignment.
    if shutil.which("pdftotext"):
        try:
            proc = subprocess.run(
                ["pdftotext", "-layout", str(file_path), "-"],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                text = proc.stdout.strip()
        except Exception as exc:
            warnings.append(f"pdftotext warning: {exc}")

    # Fall back to pypdf if pdftotext is missing or returned minimal text.
    if len(text) < 20:
        chunks: list[str] = []
        try:
            reader = PdfReader(str(file_path))
            for page in reader.pages:
                chunks.append(page.extract_text() or "")
            pypdf_text = "\n".join(chunks).strip()
            if len(pypdf_text) > len(text):
                text = pypdf_text
        except Exception as exc:
            warnings.append(f"pypdf read warning: {exc}")

    # Last-resort OCR fallback for scanned image-only PDFs (up to 5 pages).
    if len(text) < 20 and shutil.which("pdftoppm") and shutil.which("tesseract"):
        try:
            with tempfile.TemporaryDirectory(prefix="costco-pdf-ocr-") as tmp_dir:
                prefix = Path(tmp_dir) / "page"
                proc = subprocess.run(
                    ["pdftoppm", "-png", "-r", "200", "-f", "1", "-l", "5", str(file_path), str(prefix)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                if proc.returncode == 0:
                    ocr_chunks: list[str] = []
                    for img_path in sorted(Path(tmp_dir).glob("page*.png")):
                        page_text, page_warns = extract_text_from_image(img_path)
                        if page_text.strip():
                            ocr_chunks.append(page_text.strip())
                        warnings.extend(page_warns)
                    ocr_text = "\n".join(ocr_chunks).strip()
                    if len(ocr_text) > len(text):
                        text = ocr_text
        except Exception as exc:
            warnings.append(f"PDF OCR fallback warning: {exc}")

    if len(text) < 20:
        warnings.append(
            "This PDF appears to be a scanned image with minimal embedded text. Install Tesseract OCR (or run via Docker) or paste the text directly."
        )
    return text, warnings


def extract_text_from_image(file_path: Path) -> tuple[str, list[str]]:
    import tempfile

    warnings: list[str] = []
    if not shutil.which("tesseract"):
        warnings.append(
            "Local Tesseract OCR is not installed on this host. Your screenshot was saved — either paste the receipt text (iOS Live Text / Google Lens), install `tesseract-ocr`, or run via Docker (which includes OCR)."
        )
        return "", warnings

    target_path = file_path
    tmp_oriented: Path | None = None
    try:
        from PIL import Image, ImageOps

        with Image.open(file_path) as raw_img:
            exif = raw_img.getexif()
            orientation = exif.get(274, 1) if exif else 1
            if orientation and orientation != 1:
                transposed = ImageOps.exif_transpose(raw_img)
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                    transposed.save(tf.name)
                    tmp_oriented = Path(tf.name)
                    target_path = tmp_oriented
    except Exception:
        pass

    try:
        proc = subprocess.run(
            ["tesseract", str(target_path), "stdout", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip(), warnings
        warnings.append(f"Tesseract returned exit code {proc.returncode}: {proc.stderr.strip()[:200]}")
    except Exception as exc:
        warnings.append(f"Tesseract OCR failed: {exc}")
    finally:
        if tmp_oriented is not None:
            tmp_oriented.unlink(missing_ok=True)
    return "", warnings


def parse_with_vision_ai(
    file_path: Path, mime_type: str, settings: Settings
) -> tuple[dict[str, Any] | None, str | None]:
    """Optional Vision AI fallback (only called if explicitly configured via .env)."""
    provider = settings.vision_provider.lower().strip()
    if not settings.vision_api_key or provider not in {"gemini", "openai"}:
        return None, None

    prompt = (
        "Extract this Costco receipt as strict JSON with keys: "
        "purchase_date (YYYY-MM-DD), receipt_number (string), warehouse_code (string), "
        "channel ('warehouse' or 'online'), items (array of {item_number, raw_description, qty, unit_price_paid, instant_savings_applied}). "
        "Match discount/instant-savings lines like '345678 /1234567 10.00-' to the referenced item_number as positive instant_savings_applied per unit. "
        "Return JSON only."
    )
    img_b64 = base64.b64encode(file_path.read_bytes()).decode("ascii")

    try:
        if provider == "gemini":
            model = settings.vision_model or "gemini-2.5-flash"
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            body = {
                "contents": [
                    {
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": mime_type, "data": img_b64}},
                        ]
                    }
                ],
                "generationConfig": {"responseMimeType": "application/json"},
            }
            resp = httpx.post(
                url,
                headers={"x-goog-api-key": settings.vision_api_key},
                json=body,
                timeout=35,
            )
            resp.raise_for_status()
            text_out = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        else:
            model = settings.vision_model or "gpt-4o-mini"
            resp = httpx.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.vision_api_key}"},
                json={
                    "model": model,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:{mime_type};base64,{img_b64}"},
                                },
                            ],
                        }
                    ],
                },
                timeout=35,
            )
            resp.raise_for_status()
            text_out = resp.json()["choices"][0]["message"]["content"]

        parsed = json.loads(text_out)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("items"), list):
            return None, "Vision AI returned unexpected JSON shape."
        return parsed, None
    except Exception as exc:
        return None, f"Vision AI fallback error: {exc}"


def _unwrap_costco_graphql_receipts(loaded: Any) -> list[dict[str, Any]]:
    """Extract one or more receipt dicts from bare lists or Costco.com JSON wrappers.

    Supports:
    - Single receipt object: `{...}`
    - Bare JSON array: `[{...}, {...}]`
    - List wrapper: `{"receipts": [...]}`
    - Legacy GraphQL wrapper: `{"data": {"receipts": [...]}}`
    - Current GraphQL wrapper: `{"data": {"receiptsWithCounts": {"receipts": [...]}}}`
    """
    if isinstance(loaded, list):
        out: list[dict[str, Any]] = []
        for entry in loaded:
            if isinstance(entry, dict):
                out.extend(_unwrap_costco_graphql_receipts(entry))
        return out
    if not isinstance(loaded, dict):
        raise ValueError("JSON receipt must be an object or array of objects.")

    gql_data = loaded.get("data")
    if isinstance(gql_data, dict):
        rwc = gql_data.get("receiptsWithCounts")
        if isinstance(rwc, dict) and isinstance(rwc.get("receipts"), list):
            return [r for r in rwc["receipts"] if isinstance(r, dict)]
        legacy = gql_data.get("receipts")
        if isinstance(legacy, list):
            return [r for r in legacy if isinstance(r, dict)]

    top_list = loaded.get("receipts")
    if isinstance(top_list, list):
        return [r for r in top_list if isinstance(r, dict)]

    return [loaded]


def _parse_single_json_receipt(
    data: dict[str, Any],
    raw_json_chunk: str,
    warehouses: list[dict[str, Any]],
    fallback_date: date,
) -> dict[str, Any]:
    raw_date = str(
        data.get("purchase_date")
        or data.get("transactionDate")
        or data.get("transactionDateTime")
        or fallback_date.isoformat()
    )
    purchase_date = raw_date[:10]
    date.fromisoformat(purchase_date)  # validate ISO date

    wh_code = str(data.get("warehouse_code") or data.get("warehouseNumber") or "").strip().lstrip("#")
    warehouse_id = None
    warehouse_label = str(data.get("warehouse_label") or data.get("warehouseName") or "")
    for wh in warehouses:
        if wh_code and wh["code"].lstrip("0") == wh_code.lstrip("0"):
            warehouse_id = int(wh["id"])
            warehouse_label = f"#{wh['code']} {wh['name']}"
            break
    if not warehouse_id and not warehouse_label:
        warehouse_id, warehouse_label = match_warehouse(wh_code, warehouses)

    raw_items = data.get("items") or data.get("itemArray") or []
    items: list[dict[str, Any]] = []
    items_by_number: dict[str, list[dict[str, Any]]] = {}
    pending_modifiers: list[tuple[str, float]] = []

    for entry in raw_items:
        if not isinstance(entry, dict):
            continue

        # Costco GraphQL stores "/ITEM_NUMBER" discount cross-references in frenchItemDescription1
        fr_desc = str(entry.get("frenchItemDescription1") or "").strip()
        mod_match = re.match(r"^/\s*(\d{4,10})", fr_desc)
        if mod_match:
            ref_num = normalize_item_number(mod_match.group(1))
            mod_amt = float(entry.get("amount") or entry.get("discount") or 0.0)
            if mod_amt < 0:
                pending_modifiers.append((ref_num, abs(mod_amt)))
            continue

        item_num = normalize_item_number(
            str(entry.get("item_number") or entry.get("itemNumber") or "")
        )
        if len(item_num) < 4:
            continue
        desc = str(entry.get("raw_description") or entry.get("itemDescription01") or "").strip()
        qty = float(entry.get("qty") or entry.get("unit") or 1.0)
        if qty <= 0:
            qty = 1.0
        price = float(entry.get("unit_price_paid") or entry.get("amount") or 0.0)
        disc = float(entry.get("instant_savings_applied") or entry.get("discount") or 0.0)
        if qty > 1 and "amount" in entry and "unit_price_paid" not in entry:
            price = round(price / qty, 2)
        item_obj = {
            "item_number": item_num,
            "raw_description": desc,
            "clean_name": str(entry.get("clean_name") or _prettify_name(desc)),
            "qty": qty,
            "unit_price_paid": round(price, 2),
            "instant_savings_applied": round(abs(disc), 2),
        }
        items.append(item_obj)
        items_by_number.setdefault(item_num, []).append(item_obj)

    for ref_num, total_disc in pending_modifiers:
        if ref_num in items_by_number:
            target = items_by_number[ref_num][-1]
            per_unit = round(total_disc / max(target["qty"], 1.0), 2)
            target["instant_savings_applied"] = round(target["instant_savings_applied"] + per_unit, 2)

    channel = str(data.get("channel") or "warehouse")
    if channel not in {"warehouse", "online"}:
        channel = "warehouse"

    raw_subtotal = data.get("subtotal") if "subtotal" in data else data.get("subTotal")
    subtotal = float(raw_subtotal) if raw_subtotal not in (None, "") else None
    return {
        "receipt_number": str(data.get("receipt_number") or data.get("transactionBarcode") or ""),
        "purchase_date": purchase_date,
        "warehouse_id": None if channel == "online" else warehouse_id,
        "warehouse_label": "Costco.com (Online)" if channel == "online" else warehouse_label,
        "channel": channel,
        "subtotal": subtotal,
        "raw_text": raw_json_chunk[:50000],
        "items": items,
        "warnings": [] if items else ["No valid items found in JSON payload."],
    }


def parse_json_receipts(
    raw_json: str, warehouses: list[dict[str, Any]], fallback_date: date
) -> list[dict[str, Any]]:
    """Parse one or many Costco JSON receipts from a single export payload."""
    loaded = json.loads(raw_json)
    receipt_dicts = _unwrap_costco_graphql_receipts(loaded)
    if not receipt_dicts:
        raise ValueError("No receipts found in JSON payload.")
    is_bulk = len(receipt_dicts) > 1
    return [
        _parse_single_json_receipt(
            entry,
            json.dumps(entry) if is_bulk else raw_json,
            warehouses,
            fallback_date,
        )
        for entry in receipt_dicts
    ]


def parse_json_receipt(raw_json: str, warehouses: list[dict[str, Any]], fallback_date: date) -> dict[str, Any]:
    """Parse the first receipt from a normalized JSON export or Costco.com GraphQL payload."""
    return parse_json_receipts(raw_json, warehouses, fallback_date)[0]


def is_valid_image_bytes(raw_bytes: bytes) -> bool:
    """Confirm uploaded image bytes can actually be opened by Pillow."""
    from PIL import Image

    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            img.verify()
        return True
    except Exception:
        return False
