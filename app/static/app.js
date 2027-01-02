/* Costco Adjust — zero-build vanilla JS client (CSP-safe, no inline handlers) */
(() => {
  "use strict";

  const SAMPLE_RECEIPT = `COSTCO WHOLESALE
Main Street #1001
1000 Main St
Anytown, USA 12345

11/25/2026 14:22
Receipt #: 21000100000002611250001

1648210  HUGGIES PLUS SZ 4         49.99 N
1290411  CHARMIN ULTRA SOFT 30RL   29.99 N
345678   /1290411                   6.00-
2 @ 14.99  29.98
1503982  ORG CHOBANI GREEK YOGURT  29.98 N
1884210  KS PAPER TOWELS 12RL      22.99 N

SUBTOTAL                           126.95`;

  function showToast(msg, isError = false) {
    const el = document.getElementById("toast");
    if (!el) return;
    el.textContent = msg;
    el.style.background = isError ? "#991b1b" : "#111827";
    el.hidden = false;
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => { el.hidden = true; }, 3200);
  }

  async function apiJson(url, options = {}) {
    const resp = await fetch(url, options);
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const data = await resp.json();
        detail = data.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return resp.json();
  }

  function createEl(tag, attrs = {}, children = []) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "text") el.textContent = v;
      else if (k === "class") el.className = v;
      else el.setAttribute(k, String(v));
    }
    for (const c of children) el.appendChild(c);
    return el;
  }

  let rowCounter = 0;

  function addReviewRow(item = {}) {
    const container = document.getElementById("review-items-container");
    if (!container) return;
    const idx = ++rowCounter;
    const row = createEl("div", { class: "review-item-row" });

    const numInput = createEl("input", {
      type: "text",
      name: `item_number_${idx}`,
      class: "ri-num",
      placeholder: "Item #",
      "aria-label": "Item number",
      value: item.item_number || "",
      required: "required",
    });
    const nameInput = createEl("input", {
      type: "text",
      name: `item_name_${idx}`,
      class: "ri-name",
      placeholder: "Description",
      "aria-label": "Item description",
      value: item.clean_name || item.raw_description || "",
      required: "required",
    });
    const qtyInput = createEl("input", {
      type: "number",
      name: `item_qty_${idx}`,
      class: "ri-qty",
      step: "any",
      min: "0.01",
      title: "Quantity",
      "aria-label": "Quantity",
      placeholder: "Qty",
      value: item.qty != null ? item.qty : 1,
      required: "required",
    });
    const priceInput = createEl("input", {
      type: "number",
      name: `item_price_${idx}`,
      class: "ri-price",
      step: "0.01",
      min: "0",
      title: "Unit price paid before instant savings",
      "aria-label": "Unit price paid",
      placeholder: "Price $",
      value: item.unit_price_paid != null ? Number(item.unit_price_paid).toFixed(2) : "",
      required: "required",
    });
    const discInput = createEl("input", {
      type: "number",
      name: `item_disc_${idx}`,
      class: "ri-disc",
      step: "0.01",
      min: "0",
      title: "Instant savings already applied per unit",
      "aria-label": "Instant savings applied per unit",
      placeholder: "Off $",
      value: item.instant_savings_applied != null ? Number(item.instant_savings_applied).toFixed(2) : "0.00",
    });
    const removeBtn = createEl("button", {
      type: "button",
      class: "btn btn-danger-ghost btn-sm",
      "data-action": "remove-review-item",
      title: "Remove row",
      text: "×",
    });

    row.append(numInput, nameInput, qtyInput, priceInput, discInput, removeBtn);
    container.appendChild(row);
  }

  function openReview(parsed) {
    const section = document.getElementById("review-section");
    if (!section) return;

    document.getElementById("rev-source").value = parsed.source || "manual";
    document.getElementById("rev-orig-file").value = parsed.original_filename || "";
    document.getElementById("rev-stored-file").value = parsed.stored_filename || "";
    const shaEl = document.getElementById("rev-file-sha");
    if (shaEl) shaEl.value = parsed.file_sha256 || "";
    document.getElementById("rev-raw-text").value = parsed.raw_text || "";
    document.getElementById("rev-date").value = parsed.purchase_date || new Date().toISOString().slice(0, 10);
    document.getElementById("rev-channel").value = parsed.channel || "warehouse";
    document.getElementById("rev-warehouse").value = parsed.warehouse_id || "";
    document.getElementById("rev-number").value = parsed.receipt_number || "";
    document.getElementById("rev-notes").value = "";

    const dupBox = document.getElementById("review-dup-box");
    const dupText = document.getElementById("review-dup-text");
    const allowDup = document.getElementById("rev-allow-dup");
    if (allowDup) allowDup.checked = false;
    if (dupBox && dupText) {
      if (parsed.duplicate_receipt) {
        const d = parsed.duplicate_receipt;
        dupText.textContent = `Possible duplicate of saved receipt #${d.id} (${d.purchase_date} · ${d.warehouse_label || "Warehouse"}, matched by ${d.match_reason}).`;
        dupBox.hidden = false;
      } else {
        dupBox.hidden = true;
      }
    }

    const warnBox = document.getElementById("review-warnings");
    if (parsed.warnings && parsed.warnings.length) {
      warnBox.textContent = parsed.warnings.join(" • ");
      warnBox.hidden = false;
    } else {
      warnBox.hidden = true;
    }

    const container = document.getElementById("review-items-container");
    container.innerHTML = "";
    const items = parsed.items && parsed.items.length ? parsed.items : [{}];
    for (const it of items) addReviewRow(it);

    section.hidden = false;
    section.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  let pendingBulkJsonFile = null;
  let pendingBulkData = null;

  let uploadQueue = [];
  let queueIndex = 0;
  let queueSaved = 0;
  let queueSkipped = 0;
  let queueMatches = 0;

  function resetQueue() {
    uploadQueue = [];
    queueIndex = 0;
    queueSaved = 0;
    queueSkipped = 0;
    queueMatches = 0;
    const bar = document.getElementById("review-queue-bar");
    if (bar) bar.hidden = true;
    const saveBtn = document.getElementById("save-receipt-btn");
    if (saveBtn) saveBtn.textContent = "Save Receipt & Check Deals";
  }

  function showCurrentQueueItem() {
    const revSec = document.getElementById("review-section");
    if (queueIndex >= uploadQueue.length) {
      const saved = queueSaved;
      const skipped = queueSkipped;
      const matches = queueMatches;
      resetQueue();
      if (revSec) revSec.hidden = true;
      const parts = [`Done! Saved ${saved}`];
      if (skipped > 0) parts.push(`skipped ${skipped}`);
      if (matches > 0) parts.push(`${matches} new match(es)`);
      showToast(parts.join(", "));
      if (saved > 0) setTimeout(() => window.location.reload(), 900);
      return;
    }
    const entry = uploadQueue[queueIndex];
    openReview(entry.parsed);
    const bar = document.getElementById("review-queue-bar");
    const txt = document.getElementById("review-queue-text");
    if (bar && txt) {
      const label = entry.filename ? ` (${entry.filename})` : "";
      txt.textContent = `Receipt ${queueIndex + 1} of ${uploadQueue.length}${label}`;
      bar.hidden = false;
    }
    const saveBtn = document.getElementById("save-receipt-btn");
    if (saveBtn) {
      saveBtn.textContent = queueIndex < uploadQueue.length - 1 ? "Save & Next" : "Save Receipt & Finish";
    }
  }

  function computeBulkNewCount(parsed) {
    if (!parsed) return 0;
    const allowDup = Boolean(document.getElementById("bulk-allow-dup")?.checked);
    return (parsed.receipts || []).filter((r) => {
      if (!r.item_count) return false;
      if (r.duplicate_receipt && !allowDup) return false;
      return true;
    }).length;
  }

  function updateBulkImportButton() {
    const btn = document.getElementById("bulk-import-confirm-btn");
    if (!btn || !pendingBulkData) return;
    const count = computeBulkNewCount(pendingBulkData);
    btn.textContent = count > 0
      ? `Import ${count} Receipt${count === 1 ? "" : "s"} & Check Deals`
      : "No Importable Receipts";
    btn.disabled = count === 0;
  }

  function openBulkReview(parsed, fileObj) {
    const section = document.getElementById("bulk-json-section");
    const reviewSec = document.getElementById("review-section");
    if (reviewSec) reviewSec.hidden = true;
    if (!section) return;

    pendingBulkJsonFile = fileObj;
    pendingBulkData = parsed;

    const allowDupEl = document.getElementById("bulk-allow-dup");
    if (allowDupEl) allowDupEl.checked = false;

    const summaryEl = document.getElementById("bulk-summary-text");
    if (summaryEl) {
      summaryEl.textContent =
        `Found ${parsed.receipt_count} receipt(s) in ${parsed.original_filename || "file"}: ` +
        `${parsed.new_count} ready to import, ${parsed.duplicate_count} duplicate(s), ` +
        `${parsed.empty_count} without line items.`;
    }

    const tbody = document.getElementById("bulk-receipts-tbody");
    if (tbody) {
      tbody.innerHTML = "";
      for (const r of parsed.receipts || []) {
        let statusText = "Ready";
        let statusClass = "pill pill-ok";
        if (!r.item_count) {
          statusText = "No items";
          statusClass = "pill pill-warn";
        } else if (r.duplicate_receipt) {
          statusText = `Duplicate (${r.duplicate_receipt.match_reason})`;
          statusClass = "pill pill-warn";
        }
        const subText = r.subtotal != null ? `$${Number(r.subtotal).toFixed(2)}` : "n/a";
        const tr = createEl("tr", {}, [
          createEl("td", { text: r.purchase_date || "" }),
          createEl("td", { text: r.warehouse_label || (r.channel === "online" ? "Online" : "Warehouse") }),
          createEl("td", { text: r.receipt_number || "n/a" }),
          createEl("td", { text: String(r.item_count || 0) }),
          createEl("td", { text: subText }),
          createEl("td", {}, [createEl("span", { class: statusClass, text: statusText })]),
        ]);
        tbody.appendChild(tr);
      }
    }

    updateBulkImportButton();
    section.hidden = false;
    section.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // Global delegated click actions
  document.addEventListener("click", async (evt) => {
    const btn = evt.target.closest("[data-action]");
    if (!btn) return;
    const action = btn.getAttribute("data-action");

    try {
      if (action === "copy") {
        const val = btn.getAttribute("data-copy") || "";
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(val);
        } else {
          const ta = document.createElement("textarea");
          ta.value = val;
          document.body.appendChild(ta);
          ta.select();
          document.execCommand("copy");
          ta.remove();
        }
        showToast(`Copied item #${val}`);
      } else if (action === "sync-now") {
        btn.disabled = true;
        showToast("Syncing deals & scanning new coupon book pages…");
        const res = await apiJson("/api/sync", { method: "POST" });
        if (res.busy) {
          showToast("A sync is already running — try again in a moment.");
          return;
        }
        const m = res.matcher || {};
        showToast(`Done — ${m.created || 0} new match(es), ${m.expired || 0} expired`);
        setTimeout(() => window.location.reload(), 700);
      } else if (action === "adj-action") {
        const id = btn.getAttribute("data-id");
        const status = btn.getAttribute("data-status");
        const amount = btn.getAttribute("data-amount");
        const body = { action: status, notes: "" };
        if (status === "adjusted" && amount !== null) {
          const entered = window.prompt("Confirm refund amount received ($):", amount);
          if (entered === null) return;
          const parsedAmt = parseFloat(entered);
          if (Number.isNaN(parsedAmt) || parsedAmt < 0) {
            showToast("Enter a valid dollar amount.", true);
            return;
          }
          body.actual_refund = parsedAmt;
        }
        await apiJson(`/api/adjustments/${id}/action`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        showToast(status === "adjusted" ? "Marked Adjusted ✓" : status === "dismissed" ? "Dismissed" : "Reopened");
        setTimeout(() => window.location.reload(), 450);
      } else if (action === "switch-input-tab") {
        const targetId = btn.getAttribute("data-target");
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        document.querySelectorAll(".input-tab-panel").forEach((p) => {
          p.hidden = p.id !== targetId;
        });
      } else if (action === "load-sample-receipt") {
        const ta = document.getElementById("paste-receipt-text");
        if (ta) ta.value = SAMPLE_RECEIPT;
        showToast("Sample receipt loaded — tap Parse Text");
      } else if (action === "open-blank-receipt") {
        resetQueue();
        openReview({
          source: "manual",
          purchase_date: new Date().toISOString().slice(0, 10),
          channel: "warehouse",
          items: [{}],
          warnings: [],
        });
      } else if (action === "skip-queue-item") {
        if (uploadQueue.length > 0) {
          queueSkipped += 1;
          queueIndex += 1;
          showCurrentQueueItem();
        }
      } else if (action === "close-review") {
        const savedBeforeClose = queueSaved;
        resetQueue();
        const sec = document.getElementById("review-section");
        if (sec) sec.hidden = true;
        if (savedBeforeClose > 0) {
          showToast(`Saved ${savedBeforeClose} receipt(s) before closing`);
          setTimeout(() => window.location.reload(), 700);
        }
      } else if (action === "close-bulk-review") {
        const sec = document.getElementById("bulk-json-section");
        if (sec) sec.hidden = true;
        pendingBulkJsonFile = null;
        pendingBulkData = null;
      } else if (action === "confirm-bulk-import") {
        if (!pendingBulkJsonFile) {
          showToast("No bulk JSON file loaded.", true);
          return;
        }
        const allowDup = Boolean(document.getElementById("bulk-allow-dup")?.checked);
        btn.disabled = true;
        try {
          const rawText = await pendingBulkJsonFile.text();
          const url = allowDup ? "/api/receipts/import?allow_duplicates=true" : "/api/receipts/import";
          const res = await apiJson(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: rawText,
          });
          const imported = res.imported_count || 0;
          const dupSkipped = res.skipped_duplicate_count || 0;
          const emptySkipped = res.skipped_empty_count || 0;
          const parts = [`Imported ${imported} receipt(s)`];
          if (dupSkipped) parts.push(`skipped ${dupSkipped} duplicate(s)`);
          if (emptySkipped) parts.push(`skipped ${emptySkipped} empty`);
          const newMatches = (res.matcher && res.matcher.created) || 0;
          if (newMatches) parts.push(`${newMatches} deal match(es)`);
          showToast(parts.join(", "));
          setTimeout(() => window.location.reload(), 900);
        } finally {
          btn.disabled = false;
        }
      } else if (action === "add-review-item") {
        addReviewRow({});
      } else if (action === "remove-review-item") {
        const row = btn.closest(".review-item-row");
        const container = document.getElementById("review-items-container");
        if (row && container && container.children.length > 1) row.remove();
      } else if (action === "delete-receipt") {
        if (!window.confirm("Delete this receipt and its tracked items?")) return;
        const id = btn.getAttribute("data-id");
        await apiJson(`/api/receipts/${id}`, { method: "DELETE" });
        showToast("Receipt deleted");
        setTimeout(() => window.location.reload(), 400);
      } else if (action === "delete-deal") {
        const id = btn.getAttribute("data-id");
        await apiJson(`/api/deals/${id}`, { method: "DELETE" });
        showToast("Deal removed");
        setTimeout(() => window.location.reload(), 350);
      } else if (action === "edit-receipt-item") {
        const sec = document.getElementById("edit-item-section");
        if (!sec) return;
        document.getElementById("edit-item-id").value = btn.getAttribute("data-id") || "";
        document.getElementById("edit-item-num").value = btn.getAttribute("data-item") || "";
        document.getElementById("edit-item-name").value = btn.getAttribute("data-name") || "";
        document.getElementById("edit-item-qty").value = btn.getAttribute("data-qty") || "1";
        document.getElementById("edit-item-price").value = btn.getAttribute("data-price") || "0.00";
        document.getElementById("edit-item-disc").value = btn.getAttribute("data-disc") || "0.00";
        sec.hidden = false;
        sec.scrollIntoView({ behavior: "smooth", block: "start" });
      } else if (action === "close-edit-item") {
        const sec = document.getElementById("edit-item-section");
        if (sec) sec.hidden = true;
      } else if (action === "delete-receipt-item") {
        const id = document.getElementById("edit-item-id").value;
        if (!id || !window.confirm("Delete this item from the receipt?")) return;
        await apiJson(`/api/receipt-items/${id}`, { method: "DELETE" });
        showToast("Item deleted");
        setTimeout(() => window.location.reload(), 400);
      } else if (action === "edit-receipt") {
        const sec = document.getElementById("edit-receipt-section");
        if (!sec) return;
        ["edit-item-section", "add-item-section"].forEach((s) => {
          const el = document.getElementById(s);
          if (el) el.hidden = true;
        });
        document.getElementById("edit-rec-id").value = btn.getAttribute("data-id") || "";
        document.getElementById("edit-rec-date").value = btn.getAttribute("data-date") || "";
        document.getElementById("edit-rec-channel").value = btn.getAttribute("data-channel") || "warehouse";
        document.getElementById("edit-rec-warehouse").value = btn.getAttribute("data-warehouse") || "";
        document.getElementById("edit-rec-number").value = btn.getAttribute("data-number") || "";
        document.getElementById("edit-rec-notes").value = btn.getAttribute("data-notes") || "";
        sec.hidden = false;
        sec.scrollIntoView({ behavior: "smooth", block: "start" });
      } else if (action === "close-edit-receipt") {
        const sec = document.getElementById("edit-receipt-section");
        if (sec) sec.hidden = true;
      } else if (action === "add-item-to-receipt") {
        const sec = document.getElementById("add-item-section");
        if (!sec) return;
        ["edit-item-section", "edit-receipt-section"].forEach((s) => {
          const el = document.getElementById(s);
          if (el) el.hidden = true;
        });
        document.getElementById("add-item-rec-id").value = btn.getAttribute("data-id") || "";
        const lbl = document.getElementById("add-item-rec-label");
        if (lbl) lbl.textContent = btn.getAttribute("data-label") || "";
        document.getElementById("add-item-num").value = "";
        document.getElementById("add-item-name").value = "";
        document.getElementById("add-item-qty").value = "1";
        document.getElementById("add-item-price").value = "";
        document.getElementById("add-item-disc").value = "0.00";
        sec.hidden = false;
        sec.scrollIntoView({ behavior: "smooth", block: "start" });
      } else if (action === "close-add-item") {
        const sec = document.getElementById("add-item-section");
        if (sec) sec.hidden = true;
      } else if (action === "edit-deal") {
        const sec = document.getElementById("edit-deal-section");
        if (!sec) return;
        const itemNum = btn.getAttribute("data-item") || "";
        const matchMode = btn.getAttribute("data-match-mode") || "exact";
        const isKeyword = matchMode === "keyword" || itemNum === "VAR";
        document.getElementById("edit-deal-id").value = btn.getAttribute("data-id") || "";
        const itemLabel = document.getElementById("edit-deal-item-label");
        if (itemLabel) itemLabel.textContent = isKeyword ? "Varies (keyword)" : itemNum;
        const itemNumEl = document.getElementById("edit-deal-item-number");
        if (itemNumEl) {
          itemNumEl.value = isKeyword ? "" : itemNum;
          itemNumEl.disabled = isKeyword;
          itemNumEl.placeholder = isKeyword ? "Varies (keyword match)" : "e.g. 1723203";
        }
        document.getElementById("edit-deal-name").value = btn.getAttribute("data-name") || "";
        document.getElementById("edit-deal-warehouse").value = btn.getAttribute("data-warehouse") || "";
        document.getElementById("edit-deal-promo-type").value = btn.getAttribute("data-promo-type") || "amount_off";
        document.getElementById("edit-deal-amount").value = btn.getAttribute("data-amount") || "";
        document.getElementById("edit-deal-limit").value = btn.getAttribute("data-limit") || "";
        document.getElementById("edit-deal-start").value = btn.getAttribute("data-start") || "";
        document.getElementById("edit-deal-end").value = btn.getAttribute("data-end") || "";
        sec.hidden = false;
        sec.scrollIntoView({ behavior: "smooth", block: "start" });
      } else if (action === "close-edit-deal") {
        const sec = document.getElementById("edit-deal-section");
        if (sec) sec.hidden = true;
      } else if (action === "set-primary-wh") {
        const id = btn.getAttribute("data-id");
        await apiJson(`/api/warehouses/${id}/primary`, { method: "POST" });
        showToast("Primary warehouse updated");
        setTimeout(() => window.location.reload(), 350);
      } else if (action === "delete-wh") {
        if (!window.confirm("Remove this warehouse?")) return;
        const id = btn.getAttribute("data-id");
        await apiJson(`/api/warehouses/${id}`, { method: "DELETE" });
        showToast("Warehouse removed");
        setTimeout(() => window.location.reload(), 350);
      } else if (action === "filter-deals") {
        document.querySelectorAll(".chip-btn").forEach((c) => c.classList.remove("active"));
        btn.classList.add("active");
        applyDealsFilter();
      } else if (action === "check-updates") {
        btn.disabled = true;
        showToast("Checking GitHub for new releases…");
        const upd = await apiJson("/api/update-check", { method: "POST" });
        showToast(upd.message || (upd.update_available ? `Update available: v${upd.latest_version}` : "Up to date!"));
        setTimeout(() => window.location.reload(), 700);
      } else if (action === "test-notification") {
        const res = await apiJson("/api/notifications/test", { method: "POST" });
        const first = (res.results || [])[0] || {};
        showToast(`Test alert: ${first.status || "done"} (${first.detail || ""})`);
        setTimeout(() => window.location.reload(), 900);
      }
    } catch (err) {
      showToast(err.message || "Request failed", true);
    } finally {
      if (action === "sync-now") btn.disabled = false;
    }
  });

  // Upload receipt form + selected filename feedback
  const fileInputEl = document.getElementById("receipt-file-input");
  const fileLabelEl = document.getElementById("upload-file-label");
  if (fileInputEl && fileLabelEl) {
    fileInputEl.addEventListener("change", () => {
      const files = fileInputEl.files;
      if (!files || !files.length) {
        fileLabelEl.textContent = "Tap to choose screenshot(s), photo(s), PDF(s), or JSON";
      } else if (files.length === 1) {
        fileLabelEl.textContent = `Selected: ${files[0].name}`;
      } else {
        const names = Array.from(files).slice(0, 3).map((f) => f.name).join(", ");
        const extra = files.length > 3 ? ` + ${files.length - 3} more` : "";
        fileLabelEl.textContent = `Selected ${files.length} files: ${names}${extra}`;
      }
    });
  }

  const bulkAllowDupEl = document.getElementById("bulk-allow-dup");
  if (bulkAllowDupEl) {
    bulkAllowDupEl.addEventListener("change", updateBulkImportButton);
  }

  const uploadForm = document.getElementById("upload-receipt-form");
  if (uploadForm) {
    uploadForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const input = document.getElementById("receipt-file-input");
      if (!input.files || !input.files.length) {
        showToast("Choose at least one file first.", true);
        return;
      }
      const files = Array.from(input.files);
      if (files.length === 1) {
        resetQueue();
        const fileObj = files[0];
        const fd = new FormData();
        fd.append("file", fileObj);
        try {
          showToast("Parsing receipt…");
          const parsed = await apiJson("/api/receipts/parse-upload", { method: "POST", body: fd });
          if (parsed.bulk) {
            openBulkReview(parsed, fileObj);
            showToast(`Found ${parsed.receipt_count} receipts (${parsed.new_count} new)`);
          } else {
            const bulkSec = document.getElementById("bulk-json-section");
            if (bulkSec) bulkSec.hidden = true;
            openReview(parsed);
            showToast(`Found ${parsed.items.length} item(s) - please review`);
          }
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }

      // Multi-file sequential parsing into review queue
      const bulkSec = document.getElementById("bulk-json-section");
      if (bulkSec) bulkSec.hidden = true;
      const queued = [];
      let failed = 0;
      let bulkSkipped = 0;
      for (let i = 0; i < files.length; i += 1) {
        const fileObj = files[i];
        showToast(`Parsing ${i + 1} of ${files.length}: ${fileObj.name}`);
        const fd = new FormData();
        fd.append("file", fileObj);
        try {
          const parsed = await apiJson("/api/receipts/parse-upload", { method: "POST", body: fd });
          if (parsed.bulk) {
            bulkSkipped += 1;
            continue;
          }
          queued.push({ filename: fileObj.name, parsed });
        } catch (_) {
          failed += 1;
        }
      }
      if (!queued.length) {
        const msg = bulkSkipped > 0
          ? "Bulk JSON files must be uploaded one at a time."
          : "Could not parse any of the selected files.";
        showToast(msg, true);
        return;
      }
      resetQueue();
      uploadQueue = queued;
      queueSkipped = failed + bulkSkipped;
      showCurrentQueueItem();
      const notes = [`Loaded ${queued.length} receipt(s)`];
      if (failed > 0) notes.push(`${failed} failed`);
      if (bulkSkipped > 0) notes.push(`${bulkSkipped} bulk JSON skipped`);
      showToast(notes.join(", "));
    });
  }

  // Paste receipt text form
  const pasteForm = document.getElementById("paste-receipt-form");
  if (pasteForm) {
    pasteForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = document.getElementById("paste-receipt-text").value.trim();
      if (!text) {
        showToast("Paste receipt text first.", true);
        return;
      }
      try {
        resetQueue();
        const parsed = await apiJson("/api/receipts/parse-text", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text }),
        });
        openReview(parsed);
        showToast(`Parsed ${parsed.items.length} item(s) — please review`);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // Save confirmed receipt
  const saveReceiptForm = document.getElementById("save-receipt-form");
  if (saveReceiptForm) {
    saveReceiptForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const rows = Array.from(document.querySelectorAll(".review-item-row"));
      const items = rows.map((row) => ({
        item_number: row.querySelector(".ri-num").value.trim(),
        clean_name: row.querySelector(".ri-name").value.trim(),
        raw_description: row.querySelector(".ri-name").value.trim(),
        qty: parseFloat(row.querySelector(".ri-qty").value || "1"),
        unit_price_paid: parseFloat(row.querySelector(".ri-price").value || "0"),
        instant_savings_applied: parseFloat(row.querySelector(".ri-disc").value || "0"),
      }));

      const whVal = document.getElementById("rev-warehouse").value;
      const shaEl = document.getElementById("rev-file-sha");
      const allowDupEl = document.getElementById("rev-allow-dup");
      const payload = {
        receipt_number: document.getElementById("rev-number").value.trim(),
        purchase_date: document.getElementById("rev-date").value,
        warehouse_id: whVal ? parseInt(whVal, 10) : null,
        channel: document.getElementById("rev-channel").value,
        source: document.getElementById("rev-source").value,
        original_filename: document.getElementById("rev-orig-file").value,
        stored_filename: document.getElementById("rev-stored-file").value,
        file_sha256: shaEl ? shaEl.value : "",
        raw_text: document.getElementById("rev-raw-text").value,
        notes: document.getElementById("rev-notes").value.trim(),
        allow_duplicate: Boolean(allowDupEl && allowDupEl.checked),
        items,
      };

      try {
        const res = await apiJson("/api/receipts", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const createdMatches = (res.matcher && res.matcher.created) || 0;
        if (uploadQueue.length > 0) {
          queueSaved += 1;
          queueMatches += createdMatches;
          queueIndex += 1;
          showCurrentQueueItem();
        } else {
          showToast(
            createdMatches > 0
              ? `Saved! Found ${createdMatches} price adjustment(s)`
              : "Receipt saved!"
          );
          setTimeout(() => window.location.reload(), 700);
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // Deal promo type label toggle
  const promoTypeSel = document.getElementById("deal-promo-type");
  if (promoTypeSel) {
    promoTypeSel.addEventListener("change", () => {
      const lbl = document.getElementById("deal-amount-label");
      if (lbl) lbl.textContent = promoTypeSel.value === "fixed_price" ? "Sale Price ($)" : "Amount Off ($)";
    });
  }

  // Quick Add Deal form
  const addDealForm = document.getElementById("add-deal-form");
  if (addDealForm) {
    addDealForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const promoType = document.getElementById("deal-promo-type").value;
      const amt = parseFloat(document.getElementById("deal-amount").value);
      const wh = document.getElementById("deal-warehouse").value || null;
      const endVal = document.getElementById("deal-end").value || null;
      const payload = {
        item_number: document.getElementById("deal-item").value.trim(),
        item_name: document.getElementById("deal-name").value.trim(),
        warehouse_code: wh,
        source: document.getElementById("deal-source").value,
        promo_type: promoType,
        promo_price: promoType === "fixed_price" ? amt : null,
        discount_amount: promoType === "amount_off" ? amt : null,
        promo_start: document.getElementById("deal-start").value,
        promo_end: endVal,
      };
      try {
        const res = await apiJson("/api/deals", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const hits = (res.matcher && res.matcher.created) || 0;
        showToast(hits > 0 ? `Deal saved! ${hits} new adjustment match(es)!` : "Deal saved!");
        setTimeout(() => window.location.reload(), 600);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // Bulk import deals form
  const importForm = document.getElementById("import-deals-form");
  if (importForm) {
    importForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = document.getElementById("import-deals-text").value.trim();
      if (!text) {
        showToast("Paste deal lines or CSV first.", true);
        return;
      }
      try {
        const res = await apiJson("/api/deals/import-text", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            text,
            source: document.getElementById("import-source").value,
            warehouse_code: document.getElementById("import-warehouse").value || null,
          }),
        });
        showToast(`Imported ${res.imported} deal(s) · ${(res.matcher && res.matcher.created) || 0} new match(es)`);
        setTimeout(() => window.location.reload(), 800);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // Add warehouse form
  const addWhForm = document.getElementById("add-warehouse-form");
  if (addWhForm) {
    addWhForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await apiJson("/api/warehouses", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            code: document.getElementById("wh-code").value.trim(),
            name: document.getElementById("wh-name").value.trim(),
            address: document.getElementById("wh-address").value.trim(),
          }),
        });
        showToast("Warehouse added");
        setTimeout(() => window.location.reload(), 450);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // Settings form
  const settingsForm = document.getElementById("settings-form");
  if (settingsForm) {
    settingsForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await apiJson("/api/settings", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            adjustment_window_days: parseInt(document.getElementById("set-window").value, 10),
            min_savings_amount: parseFloat(document.getElementById("set-min-savings").value),
            expiring_soon_days: parseInt(document.getElementById("set-expiring").value, 10),
            raw_file_retention_days: parseInt(document.getElementById("set-retention").value, 10),
            ntfy_url: document.getElementById("set-ntfy-url").value.trim(),
            ntfy_topic: document.getElementById("set-ntfy-topic").value.trim(),
            webhook_url: document.getElementById("set-webhook-url").value.trim(),
            send_summary_webhooks: document.getElementById("set-summary-webhooks").checked,
            enable_coupon_feed_sync: document.getElementById("set-feed-sync").checked,
            check_for_updates: document.getElementById("set-check-updates").checked,
          }),
        });
        showToast("Settings saved!");
        setTimeout(() => window.location.reload(), 450);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // Live search & source filter chips on /deals
  function applyDealsFilter() {
    const searchEl = document.getElementById("deals-search");
    const activeChip = document.querySelector(".chip-btn.active");
    const query = (searchEl ? searchEl.value : "").trim().toLowerCase();
    const src = activeChip ? activeChip.getAttribute("data-source") : "all";
    const rows = document.querySelectorAll("tr[data-deal-row]");
    let visible = 0;
    rows.forEach((row) => {
      const rowSrc = row.getAttribute("data-source") || "";
      const haystack = row.getAttribute("data-search") || "";
      const srcOk = src === "all" || rowSrc === src;
      const qOk = !query || haystack.includes(query);
      const show = srcOk && qOk;
      row.hidden = !show;
      if (show) visible += 1;
    });
    const countEl = document.getElementById("deals-visible-count");
    if (countEl) countEl.textContent = String(visible);
  }

  const dealsSearchEl = document.getElementById("deals-search");
  if (dealsSearchEl) {
    dealsSearchEl.addEventListener("input", applyDealsFilter);
  }

  // Register lightweight service worker for PWA installability
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  // Edit saved receipt item form
  const editItemForm = document.getElementById("edit-item-form");
  if (editItemForm) {
    editItemForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = document.getElementById("edit-item-id").value;
      try {
        const res = await apiJson(`/api/receipt-items/${id}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            item_number: document.getElementById("edit-item-num").value.trim(),
            clean_name: document.getElementById("edit-item-name").value.trim(),
            qty: parseFloat(document.getElementById("edit-item-qty").value || "1"),
            unit_price_paid: parseFloat(document.getElementById("edit-item-price").value || "0"),
            instant_savings_applied: parseFloat(document.getElementById("edit-item-disc").value || "0"),
          }),
        });
        const hits = (res.matcher && res.matcher.created) || 0;
        showToast(hits > 0 ? `Item updated! ${hits} new match(es)` : "Item updated!");
        setTimeout(() => window.location.reload(), 500);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // Edit saved deal form
  const editDealForm = document.getElementById("edit-deal-form");
  if (editDealForm) {
    editDealForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = document.getElementById("edit-deal-id").value;
      const promoType = document.getElementById("edit-deal-promo-type").value;
      const amt = parseFloat(document.getElementById("edit-deal-amount").value);
      const limitVal = document.getElementById("edit-deal-limit").value.trim();
      const itemNumEl = document.getElementById("edit-deal-item-number");
      const dealBody = {
        item_name: document.getElementById("edit-deal-name").value.trim(),
        warehouse_code: document.getElementById("edit-deal-warehouse").value || null,
        promo_type: promoType,
        promo_price: promoType === "fixed_price" ? amt : null,
        discount_amount: promoType === "amount_off" ? amt : null,
        promo_start: document.getElementById("edit-deal-start").value,
        promo_end: document.getElementById("edit-deal-end").value || null,
        quantity_limit: limitVal ? parseInt(limitVal, 10) : null,
      };
      if (itemNumEl && !itemNumEl.disabled && itemNumEl.value.trim()) {
        dealBody.item_number = itemNumEl.value.trim();
      }
      try {
        const res = await apiJson(`/api/deals/${id}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(dealBody),
        });
        const hits = (res.matcher && res.matcher.created) || 0;
        showToast(hits > 0 ? `Deal updated! ${hits} new match(es)` : "Deal updated!");
        setTimeout(() => window.location.reload(), 500);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // Edit saved receipt header/details form
  const editReceiptForm = document.getElementById("edit-receipt-form");
  if (editReceiptForm) {
    editReceiptForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = document.getElementById("edit-rec-id").value;
      const whVal = document.getElementById("edit-rec-warehouse").value;
      try {
        const res = await apiJson(`/api/receipts/${id}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            purchase_date: document.getElementById("edit-rec-date").value,
            channel: document.getElementById("edit-rec-channel").value,
            warehouse_id: whVal ? parseInt(whVal, 10) : null,
            receipt_number: document.getElementById("edit-rec-number").value.trim(),
            notes: document.getElementById("edit-rec-notes").value.trim(),
          }),
        });
        const hits = (res.matcher && res.matcher.created) || 0;
        showToast(hits > 0 ? `Receipt updated! ${hits} new match(es)` : "Receipt details updated!");
        setTimeout(() => window.location.reload(), 500);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // Add item to an already-saved receipt form
  const addItemForm = document.getElementById("add-item-form");
  if (addItemForm) {
    addItemForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const recId = document.getElementById("add-item-rec-id").value;
      try {
        const res = await apiJson(`/api/receipts/${recId}/items`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            item_number: document.getElementById("add-item-num").value.trim(),
            clean_name: document.getElementById("add-item-name").value.trim(),
            raw_description: document.getElementById("add-item-name").value.trim(),
            qty: parseFloat(document.getElementById("add-item-qty").value || "1"),
            unit_price_paid: parseFloat(document.getElementById("add-item-price").value || "0"),
            instant_savings_applied: parseFloat(document.getElementById("add-item-disc").value || "0"),
          }),
        });
        const hits = (res.matcher && res.matcher.created) || 0;
        showToast(hits > 0 ? `Item added! ${hits} new match(es)` : "Item added!");
        setTimeout(() => window.location.reload(), 500);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }
})();
