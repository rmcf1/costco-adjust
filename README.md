# Costco Adjust

> **AI Transparency Notice:** I am not a coder. I built this project for myself with AI assistance (**Google Gemini**) because I wanted a free, local way to track Costco 30-day price adjustments without paying fees or handing over my Costco login. I am sharing it here in case someone else finds it useful, wants to try it out, or has feedback to help make it better. Everything runs locally on your own machine with no hidden accounts, no telemetry, and no stored Costco credentials. The full source code, tests, and documentation are open for anyone to review or contribute to.

A free, local-first, self-hosted **Costco 30-day price adjustment tracker**.

Looking for step-by-step instructions? Read the living **[User Guide & Instruction Manual](docs/USER_GUIDE.md)** (also built right into the app at **`/guide`**).

---

## Why I Built This

I kept walking into Costco and spotting items I had bought at full price (like diapers, paper towels, and groceries) suddenly on sale within 30 days. I missed out on easy price adjustments simply because I did not keep track of every receipt and coupon book.

I built this tool for my own household with a few firm rules:

* **Free forever.** No monthly subscriptions, no paid scraping APIs, and no cloud bills.
* **Local and private.** Your receipts stay on your own computer or home server. Nothing gets uploaded to a third-party app.
* **No Costco password required.** You never have to enter your Costco login credentials anywhere.
* **Easy to use on a phone.** Bookmark it to your home screen and check off refunds right at the returns desk.

---

## Screenshots *(100% synthetic demo data)*

![Adjustments Checklist (Desktop)](docs/screenshots/adjustments.png)

| Mobile PWA Checklist | Receipts Upload & Review | Deals & Source Health |
| :---: | :---: | :---: |
| ![Mobile Checklist](docs/screenshots/mobile.png) | ![Receipts View](docs/screenshots/receipts.png) | ![Deals View](docs/screenshots/deals.png) |

---

## How Is This Different From Other Costco Trackers?

| Feature | **Costco Adjust** | Paid / Cloud Tracking Apps | AWS / LLM API Scripts | Direct `costco.com` Scrapers |
| --- | --- | --- | --- | --- |
| **Cost** | **$0 / Free forever (MIT)** | Monthly fee / freemium | Cloud + AI token bills | Often needs paid proxies |
| **Privacy & Login** | **100% local SQLite**, no Costco login | Cloud servers / account required | Uploads receipts to cloud APIs | Often requires cookies/auth |
| **US Coupon Book Deals** | **Auto-scans official page scans locally** (free Tesseract OCR, cached once per book) | Varies | Often Canada-only or paid Vision API | Frequently breaks on bot blocks |
| **Multi-size items (*"Item numbers vary"*)** | **Matches exact #, 5-digit variant prefix, & brand keywords** (with scan link to verify) | Often exact SKU only | Varies | Usually misses them |
| **30-day lot tracking & `LIMIT N`** | **Yes.** Tracks each receipt line separately, enforces `LIMIT N`, handles `TPD` checkout savings | Basic | Often collapses to `MIN(price)` | Price alerts only |
| **Phone-friendly check-off UI** | **Yes.** Installable mobile PWA, lifetime savings history, and CSV export | Mobile app | Email/CLI only | Discord/CLI only |
| **Home Assistant / `ntfy` alerts** | **Yes.** Built-in webhooks and silent live dashboard updates | No | Email only | Usually Discord only |

---

## Features at a Glance

* **Automatic US Coupon Book & Weekly Deal Sync:** Downloads active full-resolution coupon book scans once, runs **2x upscaled green-channel Tesseract OCR** (makes red `SAVE $10*` badges crisp), extracts item numbers, dollar-off amounts, and `LIMIT N`, and caches every page in SQLite (`coupon_pages`) so future syncs take about 2 seconds.
* **Smart 3-tier matching:** Checks **exact item #** first, then **5-digit variant prefix** (`partial_item`), then **brand keywords** for ads that say *"Item numbers vary."* (like Huggies and Pampers). Variant and name matches display a clear verification pill and a direct **View Coupon Scan** link.
* **Duplicate-proof receipt ingestion:** Supports screenshot/photo OCR, PDF text extraction (`pypdf` and `pdftotext`), Paste Text, Manual Entry, and Costco.com GraphQL JSON (`data.receiptsWithCounts.receipts` and legacy `data.receipts`, including `frenchItemDescription1` discounts). Repairs common OCR digit typos (`OoBbIlSsGg` to `0088115599`), merges `TPD/` checkout discounts, checks the printed **Subtotal**, and catches duplicate uploads using SHA-256 hashes, receipt numbers, or date + warehouse + subtotal.
* **Storage-friendly privacy:** Configurable raw receipt file retention (`0` deletes right after save, `45` keeps through the 30-day window plus a 15-day buffer, `-1` keeps forever), plus automatic 24-hour cleanup of abandoned preview uploads.
* **Live `/guide` & drift tests:** The instruction manual ([docs/USER_GUIDE.md](docs/USER_GUIDE.md)) renders right inside the app at `/guide`, and `pytest` verifies that it stays in sync with routes, settings, and version numbers.
* **Optional extras (no lock-in):** Home Assistant integration guide ([docs/home-assistant.md](docs/home-assistant.md)), `ntfy` push alerts, optional Vision AI API fallback, and optional HTTP Basic or API Key authentication (`APP_PASSWORD` / `API_KEY`).

---

## Quick Start: Download, Setup & Use

> **Before you start:** Costco Adjust is not a website or an app store download. It runs privately on your own computer (Windows, Mac, or Linux) so your receipts never leave your home. You do not need to know how to code. The beginner setup below uses **Docker Desktop** and takes about 5 minutes the first time.

### Beginner Setup (Windows, Mac, or Linux, No Coding Needed)

1. **Install Docker Desktop** (free for personal use) from [docker.com/products/docker-desktop](https://www.docker.com/products/docker-desktop/). Open Docker Desktop once and wait until it says it is running.
2. **Download Costco Adjust:**
   * Scroll to the top of this GitHub page.
   * Click the green **`<> Code`** button, then click **`Download ZIP`**.
   * Unzip the downloaded file into a folder you can easily find (for example, `Documents/costco-adjust-main`).
3. **Open a terminal inside that folder:**
   * **Windows:** Open the unzipped folder in File Explorer, click the address bar at the top, type `cmd`, and press Enter.
   * **Mac:** Open the **Terminal** app, type `cd ` (with a space after `cd`), drag the unzipped folder into the Terminal window, and press Enter.
   * **Linux:** Right-click inside the unzipped folder and choose **Open in Terminal**.
4. **Start Costco Adjust:** Paste this single command and press Enter:
   ```bash
   docker compose up -d --build
   ```
   Wait 1 to 2 minutes the first time while it downloads and sets everything up (screenshot OCR is included automatically).
5. **Open the app:** In your web browser, go to **`http://localhost:8088`**.

<details>
<summary><strong>How do I open it on my phone?</strong></summary>

1. Connect your phone to the **same home Wi-Fi** as the computer running Costco Adjust.
2. Find your computer's local IP address:
   * **Windows:** In Command Prompt, type `ipconfig` and look for **IPv4 Address** (for example, `192.168.1.50`).
   * **Mac:** Open **System Settings > Wi-Fi > Details** and look for **IP Address**.
   * **Linux:** Type `hostname -I` in a terminal and use the first address.
3. On your phone browser, open `http://THAT-IP-ADDRESS:8088` (for example, `http://192.168.1.50:8088`).
4. Tap **Share > Add to Home Screen** (iPhone) or **Menu > Add to Home Screen** (Android) so it opens like an app.

</details>

<details>
<summary><strong>Does my computer need to stay on?</strong></summary>

Yes, while you want to use it or let it check for new deals automatically. If you turn your computer off, your saved receipts stay completely safe and the app picks right back up when the computer and Docker Desktop start again. If you have an always-on computer (like a mini PC, NAS, or Raspberry Pi), running it there works best.

</details>

<details>
<summary><strong>How do I stop, update, or remove it?</strong></summary>

Open a terminal inside the `costco-adjust` folder and run:
* **Stop:** `docker compose down`
* **Start again later:** `docker compose up -d`
* **Update to a newer version:** Costco Adjust shows a read-only **Update available** banner in **Settings** when a new release is posted (it never auto-installs code behind your back). Run **`update-docker.bat`** (Windows) or **`./update-docker.sh`** (Mac/Linux). If you installed from a ZIP file, unzip the new release over your folder (keep your `data/` folder so you do not lose receipts), then run `docker compose up -d --build`. For local `git` + Python installs, run **`./update.sh`**. Prebuilt Docker images are also published on release tags at `ghcr.io/rmcf1/costco-adjust:latest`.
* **Completely remove:** Run `docker compose down --rmi all`, then delete the folder.

</details>

### First-Time Use (2 Minutes)

1. Open **`Settings`** and rename `#1001 My Home Warehouse` to your local Costco. Add any second warehouse you visit too.
2. *(Optional)* In **`Settings`**, add **`ntfy`** or a **Home Assistant webhook** and tap **Send Test Alert**.
3. Open **`Receipts`**, upload an uncropped Costco app screenshot or PDF (or paste text), review the parsed items, and tap **Save Receipt & Check Deals**.
4. Tap **`↻ Sync`** (or let the 6-hour scheduler run automatically) to scan the active Coupon Book and match items.
5. Add the page to your phone's **Home Screen** so it opens like an app at the returns desk.

---

### Advanced Setup (Docker + `git`, or Local Python with `uv`)

For developers, homelab users, and anyone who already uses `git` and the command line:

#### Docker Compose with `git`

```bash
git clone https://github.com/rmcf1/costco-adjust.git
cd costco-adjust
cp .env.example .env   # optional; defaults work without a .env file
docker compose up -d --build
```

For faster starts and updates using the prebuilt image (no local Tesseract build required):

```bash
docker compose -f docker-compose.ghcr.yml pull
docker compose -f docker-compose.ghcr.yml up -d
```

Open **`http://localhost:8088`** (or `http://<your-server-ip>:8088` from your phone or iPad).

#### Using It at the Returns Desk (Away From Home, No DDNS Needed)

Please do **not** open router ports or set up DDNS for this app. The safest, easiest, free way to use Costco Adjust on your phone inside Costco is **Tailscale**:

1. Install the free **Tailscale** app on the PC running Costco Adjust and on your phone (or iPad).
2. Sign in to the same free account on both devices.
3. Turn Tailscale on when you leave home and open `http://<your-pc-tailscale-name>:8088` in your browser (or use `tailscale serve` for tailnet-only HTTPS).
4. Tap **Share > Add to Home Screen** (Safari) or **Install app** (Chrome) for a proper Home Screen icon.

Everything stays encrypted and private to your own devices with zero router changes.

#### Local Python with `uv` (No Docker required)

```bash
git clone https://github.com/rmcf1/costco-adjust.git
cd costco-adjust

# Ubuntu / Debian OCR dependency (needed for screenshot & coupon-book OCR)
sudo apt update && sudo apt install -y tesseract-ocr tesseract-ocr-eng

uv venv .venv
uv pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8088
```

---

## Security & Privacy Defaults

* **No Costco password stored** anywhere in the app or database.
* **All data stays local** in `data/costco_adjust.db` and `data/uploads/` (both excluded by `.gitignore`).
* Optional **HTTP Basic Auth (`APP_PASSWORD`)** and **Bearer / `X-API-Key` (`API_KEY`)**. Turn these on before exposing the app outside your home network or VPN/Tailscale.
* Strict upload allowlist (`.png`, `.jpg`, `.jpeg`, `.webp`, `.pdf`, `.txt`, `.json`), 15 MB limit, Pillow image verification, randomized filenames, path-traversal protection, strict CSP (no inline scripts or handlers), parameterized SQL queries, and CSV formula-injection neutralization.
* See [SECURITY.md](SECURITY.md) for reporting vulnerabilities privately.

---

## Testing, Feedback & Contributing

```bash
.venv/bin/pytest -v
```

GitHub Actions automatically runs `pytest -v` (including the living-guide sync checks) on every push and pull request.

If you run into a bug, notice a receipt format quirk, or have an idea that would make this more useful, please open an **Issue** (redact any personal info first) or submit a **Pull Request**. See [AGENTS.md](AGENTS.md) for the living-guide checklist.

### Known Honest Limitations & Roadmap

* **Tier 2 local warehouse `.97` clearance pricing:** Costco has no official public warehouse API, so Tier 1 focuses on reliable Coupon Book and Hot Buys scanning. Every card includes a one-tap **Copy Item #** button to verify live warehouse stock and price in the Costco app.
* [ ] Optional 1-click Costco.com browser extension feeding `POST /api/receipts/import`.
* [ ] Optional Tier 2 Same-Day discount-delta check (comparing promo dollar-off amounts instead of marked-up base prices).
* [ ] Staples Watchlist (alert when favorite items go on sale even outside the 30-day window).

---

## License

[MIT](LICENSE), provided **AS IS**, without warranty of any kind. Not affiliated with or endorsed by Costco Wholesale Corporation.
