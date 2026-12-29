"""Tests for Costco receipt parser."""

from datetime import date
from pathlib import Path

from app.services.parser import parse_json_receipt, parse_json_receipts, parse_receipt_text

WAREHOUSES = [
    {"id": 1, "code": "1001", "name": "Main Street", "address": "1000 Main St, Anytown, USA 12345", "is_primary": 1},
    {"id": 2, "code": "1002", "name": "Westside", "address": "2000 West Ave, Anytown, USA 12345", "is_primary": 0},
]


def test_parse_sample_costco_receipt():
    sample = Path("sample_data/sample_receipt.txt").read_text(encoding="utf-8")
    parsed = parse_receipt_text(sample, WAREHOUSES, fallback_date=date(2026, 12, 21))

    assert parsed["purchase_date"] == "2026-11-25"
    assert parsed["warehouse_id"] == 1
    assert parsed["channel"] == "warehouse"
    assert parsed["receipt_number"] == "21000100000002611250001"
    assert parsed["subtotal"] == 126.95
    assert len(parsed["items"]) == 4

    huggies = parsed["items"][0]
    assert huggies["item_number"] == "1648210"
    assert huggies["unit_price_paid"] == 49.99
    assert huggies["instant_savings_applied"] == 0.0

    # Discount line "345678 /1290411 6.00-" attaches to Charmin
    charmin = parsed["items"][1]
    assert charmin["item_number"] == "1290411"
    assert charmin["unit_price_paid"] == 29.99
    assert charmin["instant_savings_applied"] == 6.00

    # Quantity multiplier "2 @ 14.99 29.98" attaches to Chobani
    chobani = parsed["items"][2]
    assert chobani["item_number"] == "1503982"
    assert chobani["qty"] == 2.0
    assert chobani["unit_price_paid"] == 14.99


def test_parse_west_warehouse_and_online_detection():
    west_text = """
    COSTCO WHOLESALE #1002
    2000 West Ave
    12/10/2026
    9876543  ROTISSERIE CHICKEN   4.99 N
    """
    parsed_w = parse_receipt_text(west_text, WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert parsed_w["warehouse_id"] == 2
    assert parsed_w["channel"] == "warehouse"
    assert parsed_w["purchase_date"] == "2026-12-10"

    online_text = """
    Costco.com Online Order #W123456789
    Order Date: December 12, 2026
    1122334  DYSON V10 VACUUM  399.99
    """
    parsed_o = parse_receipt_text(online_text, WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert parsed_o["channel"] == "online"
    assert parsed_o["warehouse_id"] is None
    assert parsed_o["purchase_date"] == "2026-12-12"


def test_parse_json_extension_payload():
    raw = """
    {
      "warehouseNumber": "1001",
      "transactionDate": "2026-12-01",
      "itemArray": [
        {"itemNumber": "1648210", "itemDescription01": "HUGGIES PLUS 4", "unit": 2, "amount": 99.98}
      ]
    }
    """
    parsed = parse_json_receipt(raw, WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert parsed["warehouse_id"] == 1
    assert parsed["purchase_date"] == "2026-12-01"
    assert len(parsed["items"]) == 1
    assert parsed["items"][0]["qty"] == 2.0
    assert parsed["items"][0]["unit_price_paid"] == 49.99


def test_parse_real_costco_app_receipt_markers():
    app_text = """
    MAIN STREET #1001
    1000 MAIN ST
    21000100000002611250001
    3 @ 3.99
    E       782796 ***KSWTR40PK        11.97 N
    E       2084516 FRUIT TRAY         24.99 Y
            1648210 HUGGIES SZ5        49.99 2
    2 @7.99
    E       1142830 ORG MEDITERR       15.98 N
    SUBTOTAL                           102.93
    11/25/2026 19:42 1001 204 457 704
    """
    parsed = parse_receipt_text(app_text, WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert parsed["warehouse_id"] == 1
    assert parsed["purchase_date"] == "2026-11-25"
    assert parsed["receipt_number"] == "21000100000002611250001"
    assert parsed["subtotal"] == 102.93
    assert parsed["warnings"] == []
    assert len(parsed["items"]) == 4
    assert parsed["items"][0]["item_number"] == "782796"
    assert parsed["items"][0]["qty"] == 3.0
    assert parsed["items"][0]["unit_price_paid"] == 3.99
    assert parsed["items"][1]["item_number"] == "2084516"
    assert parsed["items"][1]["unit_price_paid"] == 24.99
    assert parsed["items"][2]["item_number"] == "1648210"
    assert parsed["items"][2]["unit_price_paid"] == 49.99
    assert parsed["items"][3]["qty"] == 2.0
    assert parsed["items"][3]["unit_price_paid"] == 7.99


def test_parse_warns_on_subtotal_mismatch():
    text = """
    COSTCO WHOLESALE #1001
    11/25/2026
    1290411 CHARMIN ULTRA 29.99 N
    SUBTOTAL 79.98
    """
    parsed = parse_receipt_text(text, WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert len(parsed["items"]) == 1
    assert any("subtotal is $79.98" in w for w in parsed["warnings"])


def test_parse_comma_amounts_and_summary_instant_savings():
    text = """
    COSTCO WHOLESALE #1001
    11/27/2026
    E\t1169942\tGINGER BEER\t16.49 Y
    398961\t/1169942\t5.00-
    2 @ 549.99
    1947788\tTABLET PRO\t1,099.98 Y
    401861\t/ 1947788\t400.00-
    1999999\tMONITOR 27IN\t300.00 Y
    E\t1503826\tOAT MILK\t13.39 Y
    395569\t/1503826\t5.00-
    SUBTOTAL\t1,019.86
    INSTANT SAVINGS\t$410.00
    """
    parsed = parse_receipt_text(text, WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert parsed["subtotal"] == 1019.86
    assert parsed["warnings"] == []
    assert len(parsed["items"]) == 4

    ginger_beer = parsed["items"][0]
    assert ginger_beer["item_number"] == "1169942"
    assert ginger_beer["instant_savings_applied"] == 5.00

    tablet = parsed["items"][1]
    assert tablet["item_number"] == "1947788"
    assert tablet["qty"] == 2.0
    assert tablet["unit_price_paid"] == 549.99
    assert tablet["instant_savings_applied"] == 200.00

    oat_milk = parsed["items"][3]
    assert oat_milk["item_number"] == "1503826"
    assert oat_milk["instant_savings_applied"] == 5.00


def test_parse_four_digit_item_and_discount_ref():
    text = """
    COSTCO WHOLESALE #1001
    12/12/2026
    2 @ 16.49
    1714849\tCAT LITTER\t32.98 Y
    398901\t/1714849\t8.20-
    E\t164950\tKS PEPPERCORNS\t6.89 Y
    E\t4899\tMANDARINS\t4.99 Y
    405775\t/ 4899\t1.50-
    E\t178578\tSPKLG CIDER\t11.99 Y
    SUBTOTAL\t47.15
    INSTANT SAVINGS\t$9.70
    """
    parsed = parse_receipt_text(text, WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert parsed["subtotal"] == 47.15
    assert parsed["warnings"] == []
    assert len(parsed["items"]) == 4

    cat_litter = parsed["items"][0]
    assert cat_litter["qty"] == 2.0
    assert cat_litter["unit_price_paid"] == 16.49
    assert cat_litter["instant_savings_applied"] == 4.10

    mandarins = parsed["items"][2]
    assert mandarins["item_number"] == "4899"
    assert mandarins["unit_price_paid"] == 4.99
    assert mandarins["instant_savings_applied"] == 1.50

    cider = parsed["items"][3]
    assert cider["item_number"] == "178578"
    assert cider["instant_savings_applied"] == 0.0


def test_parse_comma_qty_discount_and_item_level_instant_savings():
    text = """
    COSTCO WHOLESALE #1001
    12/15/2026
    2 @ 1,200.00 2,400.00
    1111222\tOLED TV\t2,400.00 Y
    999888\t/1111222\t1,000.00-
    2222333\tCOFFEE BEANS\t19.99 N
    INSTANT SAVINGS\t5.00-
    SUBTOTAL\t1,414.99
    """
    parsed = parse_receipt_text(text, WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert parsed["subtotal"] == 1414.99
    assert parsed["warnings"] == []
    assert len(parsed["items"]) == 2
    assert parsed["items"][0]["qty"] == 2.0
    assert parsed["items"][0]["unit_price_paid"] == 1200.00
    assert parsed["items"][0]["instant_savings_applied"] == 500.00
    assert parsed["items"][1]["instant_savings_applied"] == 5.00


def test_parse_unmatched_discount_ref_warns_instead_of_clobbering_previous_item():
    text = """
    COSTCO WHOLESALE #1001
    12/18/2026
    1169942\tGINGER BEER\t16.49 Y
    401861\t/ 9999999\t400.00-
    SUBTOTAL\t16.49
    """
    parsed = parse_receipt_text(text, WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert len(parsed["items"]) == 1
    assert parsed["items"][0]["instant_savings_applied"] == 0.0
    assert any("9999999" in w for w in parsed["warnings"])


def test_instant_savings_footer_summary_is_not_item_discount():
    """Anonymized regression test for glued footer timestamps and INSTANT SAVINGS footer."""
    sample = Path("sample_data/sample_receipt2.txt").read_text(encoding="utf-8")
    parsed = parse_receipt_text(sample, WAREHOUSES, fallback_date=date(2025, 1, 20))

    assert parsed["purchase_date"] == "2026-12-05"
    assert parsed["warehouse_id"] == 1
    assert parsed["receipt_number"] == "21000100000002612051844"
    assert parsed["subtotal"] == 91.60
    assert parsed["warnings"] == []
    assert len(parsed["items"]) == 8

    pant = next(i for i in parsed["items"] if i["item_number"] == "2007636")
    assert pant["qty"] == 2.0
    assert pant["unit_price_paid"] == 14.99
    assert pant["instant_savings_applied"] == 5.00

    last = parsed["items"][-1]
    assert last["item_number"] == "41400"
    assert last["instant_savings_applied"] == 0.0


def test_tpd_numeric_reference_attaches_to_referenced_item():
    """TPD/1234567 (numeric reference) attaches to that item, not the last item."""
    text = """
    E   1234567 HUGGIES PLUS 4   49.99 N
    E   7654321 KIRKLAND TP      21.99 N
     TPD/1234567  4.00-
    SUBTOTAL 67.98
    """
    parsed = parse_receipt_text(text, WAREHOUSES, fallback_date=date(2026, 12, 21))
    huggies, tp = parsed["items"]
    assert huggies["item_number"] == "1234567"
    assert huggies["instant_savings_applied"] == 4.00
    assert tp["item_number"] == "7654321"
    assert tp["instant_savings_applied"] == 0.0


def test_tpd_unmatched_numeric_ref_warns():
    text = """
    E   1234567 HUGGIES PLUS 4   49.99 N
     TPD/9999999  4.00-
    SUBTOTAL 49.99
    """
    parsed = parse_receipt_text(text, WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert parsed["items"][0]["instant_savings_applied"] == 0.0
    assert any("9999999" in w for w in parsed["warnings"])


def test_parse_json_receipts_supports_arrays_and_wrappers():
    import json

    r1 = {
        "warehouseNumber": "1001",
        "transactionDate": "2026-12-01",
        "transactionBarcode": "21000100000002612010001",
        "itemArray": [
            {"itemNumber": "1648210", "itemDescription01": "HUGGIES PLUS 4", "unit": 1, "amount": 49.99}
        ],
    }
    r2 = {
        "warehouseNumber": "1002",
        "transactionDate": "2026-12-05",
        "transactionBarcode": "21000200000002612050002",
        "itemArray": [
            {"itemNumber": "1884210", "itemDescription01": "KS PAPER TOWELS", "unit": 1, "amount": 22.99}
        ],
    }

    for payload in (
        [r1, r2],
        {"receipts": [r1, r2]},
        {"data": {"receipts": [r1, r2]}},
        {"data": {"receiptsWithCounts": {"receipts": [r1, r2]}}},
    ):
        parsed = parse_json_receipts(json.dumps(payload), WAREHOUSES, fallback_date=date(2026, 12, 21))
        assert len(parsed) == 2
        assert parsed[0]["receipt_number"] == "21000100000002612010001"
        assert parsed[0]["warehouse_id"] == 1
        assert parsed[1]["receipt_number"] == "21000200000002612050002"
        assert parsed[1]["warehouse_id"] == 2

    # Backwards-compatible single-receipt helper still returns first receipt
    first = parse_json_receipt(json.dumps([r1, r2]), WAREHOUSES, fallback_date=date(2026, 12, 21))
    assert first["receipt_number"] == "21000100000002612010001"


def test_parse_items_sold_warning_clipped_subtotal_and_leading_crease_noise():
    """Anonymized regression test for leading crease noise before E, clipped SUBTO', and ITEMS SOLD."""
    text = """
    MAIN STREET #1001
    12/20/2026
    =. ~ E  1951001 SAMPLE SNACK         13.99
    0000406001 /1951001                   4.00-
    E       1927001 SAMPLE PROTEIN       19.99 A
    0000404001 /1927001                   5.00-A
    3 E     545001 SAMPLE NUTS           16.99 J
    E       30601 BANANAS                 1.49
    SUBTO’                               43.46
    TOTAL NUMBER OF ITEMS SOLD =          5
    """
    parsed = parse_receipt_text(text, WAREHOUSES, fallback_date=date(2026, 12, 29))
    nums = [it["item_number"] for it in parsed["items"]]
    assert nums == ["1951001", "1927001", "545001", "30601"]
    assert parsed["subtotal"] == 43.46
    assert parsed["items_sold"] == 5
    assert parsed["items"][0]["instant_savings_applied"] == 4.00
    assert parsed["items"][1]["instant_savings_applied"] == 5.00
    assert any("Parsed 4 item(s), but the receipt says 5 items sold" in w for w in parsed["warnings"])
