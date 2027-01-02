# Costco Adjust — User Guide & Instruction Manual

**Version:** `0.3.9` · **Last updated:** `2027-01-01`

> This is a **living document**. Anytime a feature, screen, setting, or limit is added, changed, or removed, this guide and its Change Log are updated in the same change. You can also read it anytime inside the app at **`/guide`**.

---

## 1. What Costco Adjust Does

Costco lets you request a price adjustment when an item drops in price within **30 days** of purchase. **Costco Adjust** tracks your receipts, matches item numbers against active and upcoming sales, and gives you a checkable list so you don't miss refunds.

- **Works standalone** in any phone or desktop browser (installable to your phone's home screen).
- **No Costco password required** and **no paid APIs required**.
- **Built for warehouse and online receipts** (warehouse is the main flow; Costco.com online orders are tracked separately so rules don't mix).

---

## 2. Quick Start & Opening the App

### On Your Home Network
- **Phone / PC browser:** `http://YOUR_SERVER_IP:8088` (or `http://localhost:8088` on the same machine)
- **Install on your phone:** Open the URL in Safari (iOS) or Chrome (Android) and tap **Add to Home Screen**. It opens like a native app.

### Running with Docker (For Self-Hosting / GitHub Users)
```bash
cp .env.example .env
docker compose up -d --build
```
Docker includes local screenshot OCR (`tesseract-ocr`) and PDF tools (`poppler-utils`) automatically.

### Running Permanently on Linux (`systemd` User Service)
On the Xubuntu host, Costco Adjust runs as a user service (`~/.config/systemd/user/costco-adjust.service`) so it stays online across chat sessions and VM reboots:
```bash
systemctl --user status costco-adjust      # check health
systemctl --user restart costco-adjust     # restart after updates
journalctl --user -u costco-adjust -n 50   # view recent logs
systemctl --user disable --now costco-adjust  # stop & disable
```

---

## 3. Navigation Overview

| Tab | What it's for |
| --- | --- |
| **Adjustments** (`/` · mobile: *Adjust*) | Your live checklist of eligible refunds, upcoming sales, and total savings ready to claim. |
| **Receipts** (`/receipts`) | Upload screenshots/PDFs/JSON, paste receipt text, enter items manually, review parsed rows, and browse saved receipts. |
| **Deals** (`/deals`) | View source health badges, add a single deal, bulk-import Coupon Book / Hot Buys text or CSV, and trigger a feed sync. |
| **History** (`/history`) | See completed refunds, lifetime savings claimed, dismissed/expired items, and export everything as CSV. |
| **Settings** (`/settings`) | Manage warehouses, adjustment window, minimum savings alert, raw file retention, notifications, and OCR status. |
| **Guide** (`/guide`) | This live user manual, right inside the app. |

---

## 4. Everyday Workflow (Step by Step)

### Step 1: Add a Receipt (`/receipts`)
Pick whichever input method is fastest for you:
1. **Upload File:** Choose one or more screenshots, photos, PDFs, `.txt`, or `.json` files (max 15 MB each). Tap **Parse Uploaded File(s)**.
   - *Multi-file upload queue:* Picking 2 or more screenshots, photos, PDFs, or `.txt` files parses them one by one and steps you through a **Receipt 1 of N** review queue with **Save & Next** and **Skip & Next** buttons (bulk `.json` files should still be uploaded one at a time).
   - *PDF extraction:* Prefers `pdftotext -layout` first to preserve multi-column receipt alignment, falls back to `pypdf`, and falls back to `pdftoppm` + Tesseract OCR (up to 5 pages) for scanned image-only PDFs.
   - *Tip for Costco app screenshots:* Make sure the **right-hand price column is visible** and not cropped off (use the app's **Share / Print to PDF** option, zoom out, or rotate to landscape if needed).
   - *OCR note:* On non-Docker Linux hosts, install `tesseract-ocr` once (`sudo apt update && sudo apt install -y tesseract-ocr tesseract-ocr-eng`). Costco Adjust detects it automatically with no restart needed. Alternatively, use **Paste Text** (iOS Live Text / Google Lens).
2. **Paste Text:** Copy text from the Costco app/email receipt and tap **Parse Text**. Use **Load Sample Receipt** anytime to try it out safely.
3. **Manual Entry:** Start a blank receipt and type line items directly.

Every method opens the **Review & Confirm Receipt** screen:
- Verify the **Purchase Date**, **Channel** (`Warehouse` or `Costco.com`), and **Warehouse**.
- Check each row's **Item #**, **Description**, **Qty**, **Unit Price** (before instant savings), and **Instant Off** (per-unit discount already applied on the receipt).
- **Automatic OCR hardening:** Repairs common character confusions in item numbers (e.g., `O`→`0`, `I`/`l`→`1`, `B`→`8`, `S`→`5`), attaches `TPD/` checkout-discount lines, and rejects bogus quantity multipliers that don't divide evenly into the line total.
- **Duplicate receipt protection:** Warns you if an uploaded file, barcode/receipt #, or date + warehouse + subtotal matches an already-saved receipt (blocks accidental double-saves unless you check **Save anyway**).
- **Subtotal & item-count checks:** Compares parsed items against both the printed **Subtotal** (even if OCR clips letters like `SUBTO'`) and **TOTAL NUMBER OF ITEMS SOLD = N**, showing an amber warning if the dollar sum or item count does not match.
- **Leading crease noise tolerance:** Handles minor shadow/crease symbols right before `E` / `F` item prefixes (common on folded paper receipts) and auto-rotates sideways phone photos via EXIF orientation.
- **Single and bulk JSON import:** Upload a `.json` file on `/receipts` or `POST` to `/api/receipts/import`. Accepts a single receipt object, a bare JSON array (`[...]`), `{"receipts": [...]}`, legacy `data.receipts`, and current Costco.com GraphQL `data.receiptsWithCounts.receipts` payloads (including `/ITEM_NUMBER` discount lines stored in `frenchItemDescription1`). Multi-receipt files open a preview table showing ready, duplicate, and empty receipts before importing, and skip duplicates automatically by default (up to 500 receipts and 15 MB per import).
- Tap **Save Receipt & Check Deals**. Matches appear immediately on the **Adjustments** tab.

### Step 2: Automatic Deals & Sales (`/deals`)
**You don't have to add monthly deals manually.** When `tesseract-ocr` is available (installed locally or via Docker), clicking **↻ Sync** — or waiting for the scheduled background sync — automatically:
1. Checks the Costco Insider RSS feed for the **active Monthly Coupon Book** and latest weekly coupons.
2. Downloads each **full-resolution coupon-book scan once** and runs local upscaled green-channel Tesseract OCR (cached in SQLite `coupon_pages` with a `parser_version` so each book is scanned once and automatically re-scanned once after OCR parser upgrades; old unresolved OCR rows are replaced without touching manual/CSV deals or `adjusted`/`dismissed` history).
3. Uses spatial bounding-box parsing to extract both:
   - **Exact item-number deals** (`Item 1692255` → `SAVE $4`).
   - **Superscript cent detection & cross-checks:** Costco scans print cents as superscripts with no decimal point (e.g., `SAVE $4⁵⁰*`). The parser cross-checks card-level `Instant Savings -X.XX`, `$X.XX OFF`, and `Warehouse Price` lines first, then checks split-token TSV bounding-box height/baseline, then checks the pixel-height ink profile inside merged badges (trimming trailing baseline dots like `...` so `$450` differs from full-height `$250`), and only falls back to common cent-suffix normalization when image pixels and breakdown lines are unavailable. Multi-offer boxes listing multiple `$X OFF` sub-offers are flagged in their deal note to verify the exact discount on the scan. Pages that miss their footer date range reuse the footer date range from sibling pages in the same coupon book post.
   - **Name matches** can occur when the scanner misses an item number or Costco prints *"Item numbers vary."* (e.g., **Huggies® Plus Diapers — `SAVE $10*`**). If the coupon title contains a 6- or 7-digit number, your receipt must match one of those numbers and share a keyword. Otherwise, the app skips common promotional and category words and looks for the first remaining word on the receipt. Short names like Lee also require a shared keyword like “jogger.” Generic words like “Greek yogurt” alone cannot trigger a match. Abbreviations and scan errors can still cause missed or incorrect matches. Check the brand, size, and quantity before claiming savings. These suggestions are marked **`Auto-matched by name — verify scan`** with a direct **View Coupon Scan ↗** link.

Manual entry and **Bulk Import (Text or CSV)** remain available as optional backups for local `.97` in-store sightings or custom promos:
- **Search & Filter Deals:** Use the search bar and source chips (`All`, `Coupon Book`, `Hot Buys`, `Manual`, `Online`) on `/deals` to filter quickly across 100+ tracked offers.
- **Promo Limits (`LIMIT N`) & price sanity guard:** Automatically extracted from Coupon Book scans (e.g., `Limit 3`) so buying 5 boxes doesn't over-estimate refundable savings. As a safety net across all sources, `amount_off` discounts equal to or greater than the item's `unit_price_paid` are rejected during matching.
- **Quick Add Deal:** Enter an item #, pick a source tag, and choose **$ Off (Instant Savings)** or **Fixed Sale Price**.
- **Bulk Import (Text or CSV):** Paste lines like `1648210 Huggies Plus Diapers - $10 off` or `1884210 KS Paper Towels - $18.99` (header date ranges are auto-detected).
- **Warehouse Scope:** Leave as **All (Nationwide)** for Coupon Book deals, or pick a specific warehouse (like `#1001`) for local markdowns.

### Step 3: Claim & Check Off (`/`)
- The top banner shows **total dollars ready to claim**, how many items qualify, **Adjustments claimed**, and **Saved at checkout (TPD)** (instant savings already received on your receipts).
- Matches are prioritized: **Exact item #** → **Variant match (5-digit prefix)** → **Auto-matched by name** (`Item numbers vary.`). Variant and name matches display a clear verification pill and a **View Coupon Scan ↗** link.
- Each card shows:
  - **Copyable Item #** (tap the `#...` chip to copy for quick lookup in the Costco app or at the desk)
  - Date bought, warehouse, and any **`Limit N`** cap badge
  - Price paid → current sale / promo price (**Save $X.XX**, calculated with exact Decimal/cents arithmetic)
  - Days left badge (turns **red** when inside your *Expiring Soon* threshold)
  - A **How to claim** hint tailored to whether the purchase was in-warehouse or on Costco.com
- At the returns desk, tap **✓ Mark Adjusted**, confirm the actual refund received, and it moves to **History** and adds to your **Lifetime saved** total (along with local **Spending & Savings Overview** stats for 30-day spend, 90-day spend, 6-month trends, savings rate, and top claimed items).
- Tap **Dismiss** to skip an item (you can always **Reopen** it later from **History**).
- **Upcoming Sales** lists promos starting soon while you are still inside the 30-day window.

---

## 5. Storage, Privacy & Security

- **Database:** Stored in a single local SQLite file (`data/costco_adjust.db`). Typical usage is only a few KB per receipt.
- **Raw receipt file retention (`RAW_FILE_RETENTION_DAYS` in Settings / `.env`):**
  - `0` — Delete raw uploaded image/PDF immediately after saving the receipt (~0 MB).
  - `45` *(default)* — Keep through the 30-day adjustment window plus a 15-day buffer, then auto-delete (~15–30 MB steady state).
  - `-1` — Keep forever.
  - Unreferenced preview uploads left behind after cancelling are automatically cleaned up after 24 hours.
- **Authentication:** Optional. On a trusted home LAN it runs with zero login friction. Before exposing the app outside your home network (or beyond a VPN/Tailscale), set `APP_PASSWORD` and/or `API_KEY` in `.env`.
- **Using it away from home (Tailscale, no DDNS needed):** Avoid router port forwarding and DDNS. Install the free **Tailscale** app on the host running Costco Adjust and on your phone or iPad, sign in to the same account, and open `http://<host-tailscale-name>:8088` (or use `tailscale serve` for tailnet-only HTTPS). Everything stays encrypted and private to your own devices.
- **No Costco credentials stored:** Your Costco username and password are never entered or saved in the app.
- **Database & CSV Backup:** Use **Settings > Download Database Backup** (`GET /api/backup/db`) for a safe live SQLite snapshot of your receipts, deals, history, and settings (excludes raw images in `data/uploads/`). Use **History → Export CSV** for a spreadsheet export (protected against spreadsheet formula injection).
- **Editing saved entries:** On `/receipts`, you can tap **Edit Receipt** (`PUT /api/receipts/{id}`) to fix a misread date, warehouse, channel, receipt #, or notes (expiration dates update automatically), tap **+ Add Item** (`POST /api/receipts/{id}/items`) to add a missed item, or tap **Edit** on any item row to update or **Delete Item** (`DELETE /api/receipt-items/{id}`). On `/deals`, tap **Edit** (`PUT /api/deals/{id}`) to adjust a saved deal in place, including fixing an OCR or preview-scan **Item #** typo on exact-item deals (keyword `Varies` deals stay untouched). Subtotals and adjustment matches recompute automatically.

---

## 6. Settings & Notifications

### Warehouses (`/settings`)
- Starts with one placeholder warehouse (**#1001 My Home Warehouse**) that you can rename, replace, or supplement with any number of warehouses you shop at.
- Add other warehouses, switch which one is **Primary**, or remove ones you don't use.

### Policy Defaults
- **Price Adjustment Window:** `30` days (editable).
- **Minimum Savings Alert:** `$0.01` (every penny counts by default; raise this if you only want alerts above e.g. `$3.00`).
- **Expiring Soon Threshold:** `5` days (highlights urgent cards in red and triggers expiring alerts).

### Alerts (ntfy & Home Assistant)
- **ntfy:** Enter your ntfy server URL (e.g., `https://ntfy.sh`) and a private topic name.
- **Webhook (Home Assistant / custom):** Enter your webhook endpoint URL and tap **Send Test Alert**.
- Alerts bundle eligible and expiring items together instead of spamming one ping per item, send a one-time `sync_degraded` alert if an automated deal feed stops responding, **and** push silent `summary_update` snapshots after syncs, receipt saves, and check-offs so a Home Assistant **Digital Coupons** dashboard stays live without extra phone alerts (filter on `trigger.json.event` as shown in `docs/home-assistant.md`, or turn off **Send silent `summary_update` webhooks** in Settings / `SEND_SUMMARY_WEBHOOKS=false`). See `docs/home-assistant.md` for setup details.

### Key Environment Variables (`.env`)
- `HOST`, `PORT` (`8088`), `DATA_DIR` (`./data`), `TIMEZONE` (`America/Denver`)
- `ADJUSTMENT_WINDOW_DAYS`, `MIN_SAVINGS_AMOUNT`, `EXPIRING_SOON_DAYS`, `RAW_FILE_RETENTION_DAYS`
- `VISION_PROVIDER` (`none` / `gemini` / `openai`), `VISION_API_KEY`, `VISION_MODEL`
- `APP_PASSWORD`, `API_KEY`
- `NTFY_URL`, `NTFY_TOPIC`, `NTFY_TOKEN`, `WEBHOOK_URL`, `WEBHOOK_TOKEN`, `SEND_SUMMARY_WEBHOOKS` (`true`)
- `SYNC_INTERVAL_MINUTES` (`360`; `0` disables background loop), `ENABLE_COUPON_FEED_SYNC`, `COUPON_FEED_URLS`
- `CHECK_FOR_UPDATES` (`true`; read-only daily check against GitHub Releases, never downloads or runs code)

---

## 7. Current Limitations & Troubleshooting

| Issue / Limit | What to do |
| --- | --- |
| Screenshot image upload says Tesseract OCR isn't installed | Run `sudo apt update && sudo apt install -y tesseract-ocr tesseract-ocr-eng` on the Linux host (no restart needed). Or use Docker / **Paste Text** / Vision AI in `.env`. |
| Uploaded Costco app screenshot misses items or prices | Some phone screenshots crop off the **right-hand price column** in the Costco app. Zoom out, screenshot in landscape, or save/share as a **PDF** before uploading. |
| RSS feed shows `0 item(s)` even though status is `ok` | Check that `tesseract-ocr` is installed so Costco Adjust can auto-scan coupon-book page images. Already-scanned pages are cached in SQLite (`coupon_pages`). |
| Adjustment says `Auto-matched by name — verify scan` | Multi-size items like Huggies/Pampers say *"Item numbers vary."* in the coupon book. Tap **View Coupon Scan ↗** to double-check before heading to the returns desk. |
| Want live local warehouse `.97` clearance pricing | Listed under **Tier 2 (Experimental)**. Costco has no official public API; tap any `#item` chip to copy and verify live price inside the Costco app. |
| Accidentally marked an item Adjusted or Dismissed | Open **History**, find the item, and tap **Reopen**. |
| Exported CSV / backup | Use **History → Export CSV** or back up the `data/` directory (`costco_adjust.db`). |

---

## 8. Updating Costco Adjust

For security, **Costco Adjust never silently downloads or installs code automatically.** Instead, it runs a small read-only check against GitHub Releases once a day (you can turn this off anytime under **Settings** or with `CHECK_FOR_UPDATES=false`).

When a newer version is available, **Settings** displays an **Update available** banner with a link to the release notes and the update command for your setup. Your `data/` folder (receipts, claimed savings, settings) and `.env` file are **never** touched by updates.

### Docker (Mac / Linux)
```bash
./update-docker.sh
```
Or manually:
```bash
docker compose pull --ignore-pull-failures
docker compose up -d --build
```
*(If you downloaded the ZIP without `git`, unzip the newest release over your folder while keeping your `data/` folder, then run `docker compose up -d --build`. For faster prebuilt updates without building locally, run `docker compose -f docker-compose.ghcr.yml pull && docker compose -f docker-compose.ghcr.yml up -d`.)*

### Docker Desktop (Windows)
Double-click **`update-docker.bat`** inside the project folder (or run `docker compose up -d --build` in Command Prompt).

### Local Python / `systemd` (`git` + `uv`)
```bash
./update.sh
```
This pulls fast-forward updates, updates Python packages, runs `pytest`, and automatically restarts `costco-adjust.service` if active.

### Optional: Automatic Container Updates (Opt-In Only)
If you specifically want Docker containers to update automatically, you can opt in using a standard tool like **Watchtower** pointed at `ghcr.io/rmcf1/costco-adjust:latest`. Always back up your `data/` folder first.

---

## 9. Change Log

### `0.3.9` - 2027-01-01
- **Multi-file receipt upload queue:** Added `multiple` file selection on `/receipts` so you can pick several screenshots, photos, PDFs, or `.txt` files at once and review them sequentially in a **Receipt 1 of N** queue with **Save & Next** and **Skip & Next** buttons (single-file and bulk JSON flows remain unchanged).
- **Better PDF receipt extraction:** Switched `extract_text_from_pdf()` to run `pdftotext -layout` before `pypdf` to preserve column alignment, and added an optional `pdftoppm` + Tesseract OCR fallback (up to 5 pages) for scanned image-only PDFs.
- **Edit `item_number` on `/deals`:** Added an **Item #** field inside Edit Deal (`PUT /api/deals/{id}`) so you can fix OCR or early coupon-preview typos (such as `1722303` -> `1723203`) directly in the UI without deleting and re-adding the deal. Keyword `Varies` deals remain protected.
- **Home Assistant webhook filter & toggle:** Added the missing `condition:` block on `trigger.json.event` in `docs/home-assistant.md` so silent `summary_update` payloads do not fire phone alerts, plus a **Send silent `summary_update` webhooks** toggle in Settings (`SEND_SUMMARY_WEBHOOKS=true` by default).
- **Local spending & savings analytics on `/history`:** Added 100% local SQLite stats showing 30-day spend, 90-day spend, total saved (checkout TPD + claimed adjustments), effective savings rate, a 6-month bar breakdown, and top claimed items.
- **Contextual "How to Claim" hints:** Added concise warehouse vs Costco.com claim instructions on eligible adjustment cards.

### `0.3.8` — 2026-12-29
- **Full saved-receipt editing:** Added **Edit Receipt** (`PUT /api/receipts/{id}`, recomputing item `expires_on` when the purchase date changes), **+ Add Item** (`POST /api/receipts/{id}/items`), and **Delete Item** (`DELETE /api/receipt-items/{id}`) on `/receipts`, automatically recomputing subtotals and deal matches.
- **Receipt count check & paper-receipt OCR hardening:** Added `ITEMS SOLD = N` quantity mismatch warnings, relaxed `SUBTOTAL` detection for clipped OCR (`SUBTO'`), tolerated minor leading crease/shadow noise immediately before `E`/`F` item prefixes, and added EXIF auto-rotation before Tesseract OCR on phone photos.
- **Mobile UI polish:** Kept days-left badges (`28d left`) on a single line (`white-space: nowrap`).

### `0.3.7` — 2026-12-26
- **One-click database backup:** Added `GET /api/backup/db` (online WAL-safe SQLite snapshot, auth-protected when `APP_PASSWORD` or `API_KEY` is set) and a **Download Database Backup** button under **Settings**.
- **Inline editing for saved receipt items & deals:** Added `PUT /api/receipt-items/{id}` and `PUT /api/deals/{id}` plus **Edit** buttons on `/receipts` and `/deals`. Subtotals and adjustment matches recompute automatically after saving edits.
- **Proper iPhone, iPad & Android app icons:** Added `icon-180.png` (opaque iOS `apple-touch-icon`), `icon-192.png`, and `icon-512.png`, plus Apple web-app metadata and updated `manifest.json`.
- **Remote access docs, `SECURITY.md`, & fast GHCR compose:** Added beginner-friendly Tailscale guidance (no DDNS or port forwarding) in `README.md` and `/guide`, added `SECURITY.md`, added the deferred return-receipt safety guardrail to `AGENTS.md`, and added `docker-compose.ghcr.yml` for fast prebuilt-image updates.

### `0.3.6` — 2026-12-26
- **Multi-offer Coupon Book box & `$X.XX OFF` cross-check fixes:** Extended Tier 1 OCR price cross-checks to inspect card-level `$X.XX OFF` lines (fixing multi-offer boxes like `SAVE $250...` with `$2.50 OFF` down to `$2.50`), trimmed trailing low-baseline dots (`...`) during pixel-height superscript analysis, flagged multi-offer boxes containing two or more distinct `$X[.XX] OFF` sub-offers with a verify-exact-discount note, and bumped `COUPON_OCR_PARSER_VERSION` to `3` so cached pages auto re-scan once.

### `0.3.5` — 2026-12-26
- **Coupon Book OCR superscript & date fixes:** Added 4-tier superscript cent detection (`Instant Savings` / `Warehouse Price` cross-check, split-token bounding-box height, single-token pixel-height ink profile, and cent-suffix fallback), a matcher sanity guard blocking `amount_off` discounts `>= unit_price_paid`, sibling-page footer date range reuse, and `coupon_pages.parser_version` auto re-scan on parser upgrades (replacing only unresolved auto-extracted OCR rows).

### `0.3.4` — 2026-12-25
- **Bulk JSON receipt import (community suggestion from Reddit):** Uploading a `.json` file on `/receipts` or posting to `POST /api/receipts/import` now handles bare JSON arrays (`[...]`), `{"receipts": [...]}`, `data.receipts`, and `data.receiptsWithCounts.receipts` (up to 500 receipts and 15 MB per file). Multi-receipt uploads show a preview table of ready, duplicate, and empty receipts and automatically skip duplicates (including duplicates within the same file) unless opted in.
- **Receipt text parser improvements (PR #2, thanks to `@Jasen-C`):** Added comma-formatted currency support (`$1,000+` items, quantities, discounts, and subtotals), 4-digit warehouse item numbers, skipping standalone footer `INSTANT SAVINGS $X.XX` summary lines (including comma amounts), and warning when an explicit `/ITEM_NUMBER` discount does not match any item instead of subtracting from the item above.
- **Coupon TPD & glued footer date fixes (PR #3, thanks to `@parampavar`):** Treated digit-only `TPD/<item>` references as item numbers instead of description text, recognized receipt footer dates with the time glued to the year (e.g. `12/05/202618:44`), and added an anonymized regression fixture (`sample_data/sample_receipt2.txt`).

### `0.3.3` — 2026-12-22
- **Safe read-only update notifications:** Added `app/services/update_check.py` (daily cached GitHub Releases/tag check, `CHECK_FOR_UPDATES` opt-out toggle, `GET /api/update-status`, `POST /api/update-check`), **Updates** panel and **Update available** banner in **Settings**, heading anchor links in `/guide`, safe one-command updaters (`update.sh`, `update-docker.sh`, `update-docker.bat`), and `.github/workflows/docker.yml` publishing prebuilt images to `ghcr.io/rmcf1/costco-adjust` on `v*` tags.

### `0.3.2` — 2026-12-22
- **Stricter coupon name matching (PR #1, thanks to `@proofofreach`):** Rejects false positives from generic category/promo words (like "Greek yogurt" matching Chobani), checks 6 to 7 digit SKUs left in OCR titles as a constraint, requires a second matching term for short brand names like Lee, and automatically retires stale open keyword suggestions while preserving `adjusted` and `dismissed` history.

### `0.3.1` — 2026-12-21
- **Live Home Assistant dashboard webhook snapshots:** Every outbound webhook now includes `summary` + `summary_text`, and sync cycles, receipt saves, and adjustment check-offs push a silent `event: "summary_update"` snapshot so the Home Assistant **Digital Coupons** dashboard stays live without spamming phone notifications.

### `0.3.0` — 2026-12-21
- **Duplicate receipt protection:** Added SHA-256 upload hashing (`file_sha256`), barcode/receipt # and `(date, warehouse, subtotal)` dedup checks, Review & Confirm warning box with **Save anyway** override, and HTTP `409` protection on `POST /api/receipts`.
- **Receipt OCR & JSON hardening:** Added OCR digit-confusion repair (`OoBbIlSsGg → 0088115599`), `TPD/` label discount merging, quantity multiplier sanity guard, and Costco.com GraphQL `data.receiptsWithCounts.receipts` + `frenchItemDescription1` support.
- **Matcher accuracy & limits:** Switched savings math to exact `Decimal` cents arithmetic, extracted and enforced Coupon Book `LIMIT N` quantity caps (`quantity_limit`), and added 5-digit prefix variant matching (`partial_item`) ranked cleanly between exact and keyword matches.
- **Sync reliability & UX:** Added one-time `sync_degraded` transition alerts, live search + source filter chips on `/deals`, **Saved at checkout (TPD)** summary stat on `/` and `/history`, and `schema_meta` version tracking (`v3`).

### `0.2.0` — 2026-12-21
- **Automated Coupon Book OCR Sync:** Added `app/services/coupon_ocr.py` with upscaled green-channel Tesseract TSV spatial card extraction (`SAVE $XX*` → item numbers & product titles), SQLite page caching (`coupon_pages`) so each book is scanned once, and automatic brand-keyword fallback matching for variable-SKU items (*"Item numbers vary."*, e.g. Huggies® Plus Diapers) with **View Coupon Scan ↗** links.
- Added single-flight sync locking (`threading.Lock`) and automatic 24-hour cleanup of unreferenced preview uploads.
- Added `match_mode` / `match_type` incremental SQLite migrations so existing databases upgrade seamlessly.
- Documented persistent Linux `systemd` user-service management (`costco-adjust.service`).

### `0.1.0` — 2026-12-21
- Initial Phase 1 MVP: Adjustments checklist, Receipts upload/paste/manual flow with Review & Confirm editor, Deals & Sources (Quick Add, Bulk Import text/CSV, Costco Insider RSS health check, Tier-2 experimental warehouse placeholder), History & CSV export, Settings (multi-warehouse management, policy rules, raw file retention, `ntfy`/webhook alerts), Docker Compose setup, Home Assistant guide, and this living in-app User Guide (`/guide`).
- Parser & guide refinement: Added support for Costco app receipt `***` item-description prefixes (e.g., `E 782796 ***KSWTR40PK`), numeric trailing tax-tier codes (e.g., `49.99 2`), barcode receipt-number detection, and automatic **Subtotal mismatch warnings** on the Review & Confirm screen; documented the right-column screenshot crop tip + exact Ubuntu Tesseract install command.
