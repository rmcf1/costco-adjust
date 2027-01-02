# Optional Home Assistant Integration

**Costco Adjust** is fully standalone and has zero Home Assistant dependencies.
If you already run Home Assistant, you can connect the two in 2 minutes using
its REST summary endpoint and webhook notifications.

---

## 1. REST Sensor (Eligible Count & Total Savings)

Add this to Home Assistant's `configuration.yaml` (replace `YOUR_SERVER_IP:8088`
with your host, and add an `X-API-Key` header if you set `API_KEY` in `.env`):

```yaml
rest:
  - resource: http://YOUR_SERVER_IP:8088/api/summary
    scan_interval: 1800
    sensor:
      - name: "Costco Adjustments Available"
        value_template: "{{ value_json.eligible_total }}"
        unit_of_measurement: "USD"
        icon: mdi:cash-refund
        json_attributes:
          - eligible_count
          - upcoming_count
          - upcoming_total
          - expiring_soon_count
          - earliest_days_left
          - lifetime_saved
          - top_items
```

---

## 2. Mobile Push Alerts via Webhook

1. In Home Assistant, create an automation triggered by a **Webhook**
   (e.g., webhook ID `costco_adjust`).
2. In **Costco Adjust → Settings**, set **Webhook URL** to:
   ```text
   http://YOUR_HA_IP:8123/api/webhook/costco_adjust
   ```
3. Click **Send Test Alert**.

Example Home Assistant automation (the `condition` block keeps silent `summary_update` dashboard snapshots from firing phone alerts):

```yaml
alias: Costco Price Adjustment Alert
trigger:
  - platform: webhook
    webhook_id: costco_adjust
    allowed_methods:
      - POST
condition:
  - condition: template
    value_template: "{{ trigger.json.event in ['eligible_bundle', 'expiring_bundle', 'sync_degraded', 'test'] }}"
action:
  - service: notify.mobile_app_your_phone
    data:
      title: "{{ trigger.json.title }}"
      message: "{{ trigger.json.message }}"
      data:
        url: "http://YOUR_SERVER_IP:8088/"
```

---

## 3. Unified "Digital Coupons" Dashboard & Silent Live Updates

Every webhook event emitted by **Costco Adjust** includes a `summary` object (`eligible_count`, `eligible_total`, `lifetime_saved`, `checkout_instant_savings`, `deals_count`) and `summary_text`.

After every sync, receipt save, or adjustment check-off, the app also sends a silent `event: "summary_update"` webhook so Home Assistant dashboard helpers stay current **without** triggering a phone push notification. Only `eligible_bundle`, `expiring_bundle`, `sync_degraded`, and `test` events should trigger `notify.mobile_app_*`. If you only want alert events sent to your webhook (for example, when using a simple notification relay), turn off **Send silent `summary_update` webhooks** under **Settings** or set `SEND_SUMMARY_WEBHOOKS=false` in `.env`.

Use `input_number` / `input_text` / `input_datetime` helpers with a `POST` webhook automation (`local_only: true`, `webhook_id: "<YOUR_WEBHOOK_ID>"`) to display a **Costco Price Adjustments** section directly inside an existing **Digital Coupons** dashboard.

---

## 4. Optional To-do List Mirroring

You can also mirror `trigger.json.items` into a Home Assistant `todo` list
inside that same webhook automation using `todo.add_item` so items appear right
on your family dashboard.
