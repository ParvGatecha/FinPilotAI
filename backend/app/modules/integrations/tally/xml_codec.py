"""XML request generation and response parsing for Tally Prime HTTP/XML interface."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.sax.saxutils import escape

from app.core.exceptions import AppError
from app.modules.integrations.models import TallyCommandType, TallyVoucherType

READ_OPERATION_REPORTS: dict[TallyCommandType, tuple[str, str | None]] = {
    TallyCommandType.FETCH_COMPANY_INFO: ("List of Companies", None),
    TallyCommandType.FETCH_CHART_OF_ACCOUNTS: ("List of Accounts", None),
    TallyCommandType.FETCH_LEDGERS: ("List of Accounts", "Ledger"),
    TallyCommandType.FETCH_GROUPS: ("List of Accounts", "Group"),
    TallyCommandType.FETCH_STOCK_ITEMS: ("List of Accounts", "StockItem"),
    TallyCommandType.FETCH_SALES_VOUCHERS: ("Day Book", "Sales"),
    TallyCommandType.FETCH_PURCHASE_VOUCHERS: ("Day Book", "Purchase"),
    TallyCommandType.FETCH_JOURNAL_VOUCHERS: ("Day Book", "Journal"),
    TallyCommandType.FETCH_PAYMENT_VOUCHERS: ("Day Book", "Payment"),
    TallyCommandType.FETCH_RECEIPT_VOUCHERS: ("Day Book", "Receipt"),
    TallyCommandType.FETCH_OUTSTANDING_RECEIVABLES: ("Bills Receivable", None),
    TallyCommandType.FETCH_OUTSTANDING_PAYABLES: ("Bills Payable", None),
}


def _safe_xml_text(value: Any) -> str:
    return escape(str(value or ""), {'"': "&quot;", "'": "&apos;"})


_INVALID_XML_CHAR_REF_RE = re.compile(
    r"&#0*(?:[0-8]|1[124-9]|2\d|3[01]);|&#x0*(?:[0-8bBcCeEfF]|1[0-9a-fA-F]);"
)
_INVALID_XML_CTRL_BYTES_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_NUMERIC_TOKEN_RE = re.compile(r"[+-]?[0-9,]+(?:\.[0-9]+)?")


def _safe_tally_decimal_str(raw: str | None) -> str:
    if not raw:
        return "0"
    m = _NUMERIC_TOKEN_RE.search(raw)
    if not m:
        return "0"
    cleaned = m.group(0).replace(",", "")
    try:
        return str(Decimal(cleaned))
    except InvalidOperation:
        return "0"


def _parse_xml_safely(xml_text: str) -> ET.Element:
    lowered = xml_text.lstrip()[:200].lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise AppError(
            message="XML payload contains forbidden DTD or ENTITY declaration.",
            code="TALLY_UNSAFE_XML",
            status_code=400,
        )
    sanitized = _INVALID_XML_CHAR_REF_RE.sub("", xml_text)
    sanitized = _INVALID_XML_CTRL_BYTES_RE.sub("", sanitized)
    try:
        return ET.fromstring(sanitized)
    except ET.ParseError as exc:
        raise AppError(
            message=f"Malformed Tally XML response: {exc}",
            code="TALLY_INVALID_XML",
            status_code=502,
        ) from exc


def build_read_request_xml(
    operation: TallyCommandType,
    *,
    company_name: str | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
) -> str:
    """Build a Tally Export XML request envelope for supported read operations."""
    if operation not in READ_OPERATION_REPORTS:
        raise AppError(
            message=f"Unsupported Tally read operation: {operation.value}",
            code="TALLY_UNSUPPORTED_OPERATION",
            status_code=400,
        )

    report_name, subtype = READ_OPERATION_REPORTS[operation]
    if operation == TallyCommandType.FETCH_COMPANY_INFO:
        return (
            "<ENVELOPE>\n"
            "  <HEADER>\n"
            "    <VERSION>1</VERSION>\n"
            "    <TALLYREQUEST>Export</TALLYREQUEST>\n"
            "    <TYPE>Collection</TYPE>\n"
            "    <ID>List of Companies</ID>\n"
            "  </HEADER>\n"
            "  <BODY>\n"
            "    <DESC>\n"
            "      <STATICVARIABLES>\n"
            "        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>\n"
            "      </STATICVARIABLES>\n"
            "    </DESC>\n"
            "  </BODY>\n"
            "</ENVELOPE>"
        )

    static_vars: list[str] = ["<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"]
    if company_name:
        static_vars.append(f"<SVCURRENTCOMPANY>{_safe_xml_text(company_name)}</SVCURRENTCOMPANY>")
    if from_date:
        static_vars.append(f"<SVFROMDATE>{from_date.strftime('%Y%m%d')}</SVFROMDATE>")
    if to_date:
        static_vars.append(f"<SVTODATE>{to_date.strftime('%Y%m%d')}</SVTODATE>")
    if subtype and report_name == "List of Accounts":
        static_vars.append(f"<ACCOUNTTYPE>{_safe_xml_text(subtype)}</ACCOUNTTYPE>")
    if subtype and report_name == "Day Book":
        static_vars.append(f"<VOUCHERTYPENAME>{_safe_xml_text(subtype)}</VOUCHERTYPENAME>")

    static_block = "\n        ".join(static_vars)
    return (
        "<ENVELOPE>\n"
        "  <HEADER>\n"
        "    <TALLYREQUEST>Export Data</TALLYREQUEST>\n"
        "  </HEADER>\n"
        "  <BODY>\n"
        "    <EXPORTDATA>\n"
        "      <REQUESTDESC>\n"
        f"        <REPORTNAME>{_safe_xml_text(report_name)}</REPORTNAME>\n"
        "        <STATICVARIABLES>\n"
        f"        {static_block}\n"
        "        </STATICVARIABLES>\n"
        "      </REQUESTDESC>\n"
        "    </EXPORTDATA>\n"
        "  </BODY>\n"
        "</ENVELOPE>"
    )


def build_voucher_import_xml(
    *,
    voucher_type: TallyVoucherType,
    voucher_date: date,
    external_reference: str,
    entries: list[dict[str, Any]],
    company_name: str | None = None,
    party_ledger_name: str | None = None,
    narration: str | None = None,
    place_of_supply: str | None = None,
    party_gstin: str | None = None,
    idempotency_key: str | None = None,
    inventory_items: list[dict[str, Any]] | None = None,
    base_ledger_name: str | None = None,
) -> str:
    """Build a deterministic Tally Import XML envelope for voucher creation."""
    tally_date = voucher_date.strftime("%Y%m%d")
    static_vars = (
        f"<SVCURRENTCOMPANY>{_safe_xml_text(company_name)}</SVCURRENTCOMPANY>"
        if company_name
        else ""
    )

    valid_inv: list[dict[str, Any]] = []
    if inventory_items and base_ledger_name:
        for inv in inventory_items:
            sname = str(inv.get("matched_stock_item") or "").strip()
            qty_raw = inv.get("quantity")
            amt_raw = inv.get("taxable_amount")
            if sname and qty_raw is not None and amt_raw is not None:
                qty_dec = Decimal(str(qty_raw))
                amt_dec = Decimal(str(amt_raw))
                if qty_dec > 0 and amt_dec > 0:
                    valid_inv.append(
                        {
                            "name": sname,
                            "qty": qty_dec,
                            "unit": str(inv.get("unit") or "Nos").strip() or "Nos",
                            "rate": Decimal(str(inv.get("unit_price") or (amt_dec / qty_dec))),
                            "amount": amt_dec,
                        }
                    )

    use_item_invoice = False
    if valid_inv and base_ledger_name:
        inv_sum = sum((item["amount"] for item in valid_inv), Decimal("0.00"))
        base_entries = [
            e for e in entries if str(e["ledger_name"]).strip() == base_ledger_name.strip()
        ]
        if len(base_entries) == 1 and abs(
            Decimal(str(base_entries[0]["amount"])) - inv_sum
        ) <= Decimal("0.05"):
            use_item_invoice = True

    ledger_tag = "LEDGERENTRIES.LIST" if use_item_invoice else "ALLLEDGERENTRIES.LIST"
    ledger_blocks: list[str] = []
    for entry in entries:
        entry_ledger = str(entry["ledger_name"]).strip()
        if use_item_invoice and base_ledger_name and (entry_ledger == base_ledger_name.strip()):
            continue
        amount = Decimal(str(entry["amount"]))
        is_debit = bool(entry["is_debit"])
        # In Tally XML: negative amount = Debit (Dr), positive amount = Credit (Cr)
        signed_amount = f"-{amount:.2f}" if is_debit else f"{amount:.2f}"
        is_deemed_positive = "Yes" if is_debit else "No"
        extra_entry_lines: list[str] = []
        if party_ledger_name and entry_ledger.lower() == party_ledger_name.strip().lower():
            extra_entry_lines.append("            <ISPARTYLEDGER>Yes</ISPARTYLEDGER>")
            if external_reference.strip():
                extra_entry_lines.append(
                    "            <BILLALLOCATIONS.LIST>\n"
                    f"              <NAME>{_safe_xml_text(external_reference)}</NAME>\n"
                    "              <BILLTYPE>New Ref</BILLTYPE>\n"
                    f"              <AMOUNT>{signed_amount}</AMOUNT>\n"
                    "            </BILLALLOCATIONS.LIST>"
                )
        extra_entry_xml = ("\n" + "\n".join(extra_entry_lines)) if extra_entry_lines else ""
        ledger_blocks.append(
            f"          <{ledger_tag}>\n"
            f"            <LEDGERNAME>{_safe_xml_text(entry['ledger_name'])}</LEDGERNAME>\n"
            f"            <ISDEEMEDPOSITIVE>{is_deemed_positive}</ISDEEMEDPOSITIVE>\n"
            f"            <AMOUNT>{signed_amount}</AMOUNT>"
            f"{extra_entry_xml}\n"
            f"          </{ledger_tag}>"
        )

    inventory_blocks: list[str] = []
    if use_item_invoice and base_ledger_name:
        inv_is_debit = voucher_type in (TallyVoucherType.PURCHASE, TallyVoucherType.CREDIT_NOTE)
        inv_deemed = "Yes" if inv_is_debit else "No"
        for inv in valid_inv:
            amt = inv["amount"]
            signed_amt = f"-{amt:.2f}" if inv_is_debit else f"{amt:.2f}"
            qty_str = f"{inv['qty']:g} {inv['unit']}"
            rate_str = f"{inv['rate']:.2f}/{inv['unit']}"
            inventory_blocks.append(
                "          <ALLINVENTORYENTRIES.LIST>\n"
                f"            <STOCKITEMNAME>{_safe_xml_text(inv['name'])}</STOCKITEMNAME>\n"
                f"            <ISDEEMEDPOSITIVE>{inv_deemed}</ISDEEMEDPOSITIVE>\n"
                f"            <RATE>{_safe_xml_text(rate_str)}</RATE>\n"
                f"            <AMOUNT>{signed_amt}</AMOUNT>\n"
                f"            <ACTUALQTY>{_safe_xml_text(qty_str)}</ACTUALQTY>\n"
                f"            <BILLEDQTY>{_safe_xml_text(qty_str)}</BILLEDQTY>\n"
                "            <BATCHALLOCATIONS.LIST>\n"
                "              <GODOWNNAME>Main Location</GODOWNNAME>\n"
                "              <BATCHNAME>Primary Batch</BATCHNAME>\n"
                f"              <AMOUNT>{signed_amt}</AMOUNT>\n"
                f"              <ACTUALQTY>{_safe_xml_text(qty_str)}</ACTUALQTY>\n"
                f"              <BILLEDQTY>{_safe_xml_text(qty_str)}</BILLEDQTY>\n"
                "            </BATCHALLOCATIONS.LIST>\n"
                "            <ACCOUNTINGALLOCATIONS.LIST>\n"
                f"              <LEDGERNAME>{_safe_xml_text(base_ledger_name)}</LEDGERNAME>\n"
                f"              <ISDEEMEDPOSITIVE>{inv_deemed}</ISDEEMEDPOSITIVE>\n"
                f"              <AMOUNT>{signed_amt}</AMOUNT>\n"
                "            </ACCOUNTINGALLOCATIONS.LIST>\n"
                "          </ALLINVENTORYENTRIES.LIST>"
            )

    obj_view = "Invoice Voucher View" if use_item_invoice else "Accounting Voucher View"
    optional_tags: list[str] = [f"          <PERSISTEDVIEW>{obj_view}</PERSISTEDVIEW>"]
    if use_item_invoice:
        optional_tags.append("          <ISINVOICE>Yes</ISINVOICE>")
    if party_ledger_name:
        optional_tags.append(
            f"          <PARTYLEDGERNAME>{_safe_xml_text(party_ledger_name)}</PARTYLEDGERNAME>"
        )
        optional_tags.append(
            f"          <PARTYNAME>{_safe_xml_text(party_ledger_name)}</PARTYNAME>"
        )
    if narration:
        optional_tags.append(f"          <NARRATION>{_safe_xml_text(narration)}</NARRATION>")
    if place_of_supply:
        optional_tags.append(
            f"          <PLACEOFSUPPLY>{_safe_xml_text(place_of_supply)}</PLACEOFSUPPLY>"
        )
        optional_tags.append(f"          <STATENAME>{_safe_xml_text(place_of_supply)}</STATENAME>")
        optional_tags.append("          <COUNTRYOFRESIDENCE>India</COUNTRYOFRESIDENCE>")
    if party_gstin:
        optional_tags.append(f"          <PARTYGSTIN>{_safe_xml_text(party_gstin)}</PARTYGSTIN>")
    if idempotency_key:
        escaped_key = _safe_xml_text(idempotency_key)
        optional_tags.append(
            f"          <FINPILOTIDEMPOTENCYKEY>{escaped_key}</FINPILOTIDEMPOTENCYKEY>"
        )

    entries_xml = "\n".join(ledger_blocks + inventory_blocks)
    extra_xml = ("\n" + "\n".join(optional_tags)) if optional_tags else ""

    return (
        "<ENVELOPE>\n"
        "  <HEADER>\n"
        "    <TALLYREQUEST>Import Data</TALLYREQUEST>\n"
        "  </HEADER>\n"
        "  <BODY>\n"
        "    <IMPORTDATA>\n"
        "      <REQUESTDESC>\n"
        "        <REPORTNAME>Vouchers</REPORTNAME>\n"
        "        <STATICVARIABLES>\n"
        f"          {static_vars}\n"
        "        </STATICVARIABLES>\n"
        "      </REQUESTDESC>\n"
        "      <REQUESTDATA>\n"
        '        <TALLYMESSAGE xmlns:UDF="TallyUDF">\n'
        f'          <VOUCHER VCHTYPE="{_safe_xml_text(voucher_type.value)}" ACTION="Create" '
        f'OBJVIEW="{obj_view}">\n'
        f"            <DATE>{tally_date}</DATE>\n"
        f"            <EFFECTIVEDATE>{tally_date}</EFFECTIVEDATE>\n"
        f"            <VOUCHERTYPENAME>{_safe_xml_text(voucher_type.value)}</VOUCHERTYPENAME>\n"
        f"            <REFERENCE>{_safe_xml_text(external_reference)}</REFERENCE>"
        f"{extra_xml}\n"
        f"{entries_xml}\n"
        "          </VOUCHER>\n"
        "        </TALLYMESSAGE>\n"
        "      </REQUESTDATA>\n"
        "    </IMPORTDATA>\n"
        "  </BODY>\n"
        "</ENVELOPE>"
    )


_GSTIN_STATE_MAP: dict[str, str] = {
    "01": "Jammu & Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "26": "Dadra & Nagar Haveli and Daman & Diu",
    "27": "Maharashtra",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman & Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
}


def state_name_from_gstin(gstin: str | None) -> str | None:
    """Resolve Indian state name from the first two digits of a GSTIN."""
    if not gstin or len(gstin.strip()) < 2:
        return None
    return _GSTIN_STATE_MAP.get(gstin.strip()[:2])


def build_ledger_import_xml(
    *,
    ledgers: list[dict[str, Any]],
    stock_items: list[dict[str, Any]] | None = None,
    company_name: str | None = None,
) -> str:
    """Build a Tally Import Data XML envelope for ledger, unit, and stock item masters."""
    static_vars = (
        f"<SVCURRENTCOMPANY>{_safe_xml_text(company_name)}</SVCURRENTCOMPANY>"
        if company_name
        else ""
    )
    messages: list[str] = []
    for item in ledgers:
        name = str(item["name"]).strip()
        parent = str(item["parent_name"]).strip()
        gstin = str(item.get("gstin") or "").strip().upper()
        duty_head = str(item.get("tax_duty_head") or "").strip()

        extra_tags: list[str] = [
            f"            <NAME.LIST><NAME>{_safe_xml_text(name)}</NAME></NAME.LIST>",
            f"            <PARENT>{_safe_xml_text(parent)}</PARENT>",
        ]
        if duty_head:
            extra_tags.extend(
                [
                    "            <TAXTYPE>GST</TAXTYPE>",
                    f"            <GSTDUTYHEAD>{_safe_xml_text(duty_head)}</GSTDUTYHEAD>",
                    "            <ISBILLWISEON>No</ISBILLWISEON>",
                ]
            )
        elif parent in ("Sales Accounts", "Purchase Accounts"):
            extra_tags.append("            <ISGSTAPPLICABLE>Applicable</ISGSTAPPLICABLE>")
        elif parent in ("Sundry Debtors", "Sundry Creditors"):
            extra_tags.extend(
                [
                    "            <COUNTRYNAME>India</COUNTRYNAME>",
                    "            <ISBILLWISEON>Yes</ISBILLWISEON>",
                ]
            )
            if gstin:
                extra_tags.append(f"            <PARTYGSTIN>{_safe_xml_text(gstin)}</PARTYGSTIN>")
                extra_tags.append("            <GSTREGISTRATIONTYPE>Regular</GSTREGISTRATIONTYPE>")
                state_name = _GSTIN_STATE_MAP.get(gstin[:2])
                if state_name:
                    extra_tags.append(
                        f"            <LEDSTATENAME>{_safe_xml_text(state_name)}</LEDSTATENAME>"
                    )
            else:
                extra_tags.append(
                    "            <GSTREGISTRATIONTYPE>Unregistered</GSTREGISTRATIONTYPE>"
                )

        body_tags = "\n".join(extra_tags)
        ledger_action = "Alter" if name.lower() in ("cash", "profit & loss a/c") else "Create"
        messages.append(
            '        <TALLYMESSAGE xmlns:UDF="TallyUDF">\n'
            f'          <LEDGER NAME="{_safe_xml_text(name)}" ACTION="{ledger_action}">\n'
            f"{body_tags}\n"
            "          </LEDGER>\n"
            "        </TALLYMESSAGE>"
        )

    if stock_items:
        # Ensure the root "Primary" stock group exists (TallyPrime only
        # creates it when inventory features are enabled; this is a
        # safe no-op if it already exists because Tally counts it as
        # ALTERED=0, ERRORS=0 when duplicated).
        messages.append(
            '        <TALLYMESSAGE xmlns:UDF="TallyUDF">\n'
            '          <STOCKGROUP NAME="Primary" ACTION="Create">\n'
            "            <NAME>Primary</NAME>\n"
            "            <ISADDABLE>Yes</ISADDABLE>\n"
            "          </STOCKGROUP>\n"
            "        </TALLYMESSAGE>"
        )
        units_seen: set[str] = set()
        for s_item in stock_items:
            unit_name = str(s_item.get("unit") or "Nos").strip() or "Nos"
            if unit_name.lower() not in units_seen:
                units_seen.add(unit_name.lower())
                messages.append(
                    '        <TALLYMESSAGE xmlns:UDF="TallyUDF">\n'
                    f'          <UNIT NAME="{_safe_xml_text(unit_name)}" ACTION="Create">\n'
                    f"            <NAME>{_safe_xml_text(unit_name)}</NAME>\n"
                    "            <ISSIMPLEUNIT>Yes</ISSIMPLEUNIT>\n"
                    "          </UNIT>\n"
                    "        </TALLYMESSAGE>"
                )
            item_name = str(s_item["name"]).strip()
            hsn = str(s_item.get("hsn_sac") or "").strip()
            item_tags = [
                f"            <NAME.LIST><NAME>{_safe_xml_text(item_name)}</NAME></NAME.LIST>",
                f"            <BASEUNITS>{_safe_xml_text(unit_name)}</BASEUNITS>",
                "            <GSTAPPLICABLE>Applicable</GSTAPPLICABLE>",
            ]
            if hsn:
                item_tags.append(
                    "            <HSNDETAILS.LIST>\n"
                    f"              <HSNCODE>{_safe_xml_text(hsn)}</HSNCODE>\n"
                    "            </HSNDETAILS.LIST>"
                )
            messages.append(
                '        <TALLYMESSAGE xmlns:UDF="TallyUDF">\n'
                f'          <STOCKITEM NAME="{_safe_xml_text(item_name)}" ACTION="Create">\n'
                + "\n".join(item_tags)
                + "\n          </STOCKITEM>\n"
                "        </TALLYMESSAGE>"
            )

    all_messages = "\n".join(messages)
    return (
        "<ENVELOPE>\n"
        "  <HEADER>\n"
        "    <TALLYREQUEST>Import Data</TALLYREQUEST>\n"
        "  </HEADER>\n"
        "  <BODY>\n"
        "    <IMPORTDATA>\n"
        "      <REQUESTDESC>\n"
        "        <REPORTNAME>All Masters</REPORTNAME>\n"
        "        <STATICVARIABLES>\n"
        f"          {static_vars}\n"
        "        </STATICVARIABLES>\n"
        "      </REQUESTDESC>\n"
        "      <REQUESTDATA>\n"
        f"{all_messages}\n"
        "      </REQUESTDATA>\n"
        "    </IMPORTDATA>\n"
        "  </BODY>\n"
        "</ENVELOPE>"
    )


def parse_tally_read_xml(operation: TallyCommandType, xml_text: str) -> dict[str, Any]:
    """Parse Tally Export XML response into normalized structured dictionaries."""
    root = _parse_xml_safely(xml_text)

    if operation == TallyCommandType.FETCH_COMPANY_INFO:
        companies: list[dict[str, Any]] = []
        for comp in root.findall(".//COMPANY"):
            name = (comp.findtext("NAME") or comp.attrib.get("NAME") or "").strip()
            if name:
                companies.append(
                    {
                        "name": name,
                        "guid": (comp.findtext("GUID") or "").strip() or None,
                        "gstin": (
                            comp.findtext("GSTIN") or comp.findtext("GSTREGISTRATIONNUMBER") or ""
                        ).strip()
                        or None,
                        "starting_from": (comp.findtext("STARTINGFROM") or "").strip() or None,
                        "books_from": (comp.findtext("BOOKSFROM") or "").strip() or None,
                        "tally_version": (
                            root.findtext(".//TALLYVERSION") or comp.findtext("VERSION") or ""
                        ).strip()
                        or None,
                    }
                )
        return {"companies": companies}

    if operation in (
        TallyCommandType.FETCH_CHART_OF_ACCOUNTS,
        TallyCommandType.FETCH_GROUPS,
        TallyCommandType.FETCH_LEDGERS,
        TallyCommandType.FETCH_STOCK_ITEMS,
    ):
        groups = [
            {
                "master_type": "group",
                "name": (el.attrib.get("NAME") or el.findtext("NAME") or "").strip(),
                "parent_name": (el.findtext("PARENT") or "").strip() or None,
                "guid": (el.findtext("GUID") or "").strip() or None,
                "is_revenue": (el.findtext("ISREVENUE") or "").strip().lower() == "yes",
            }
            for el in root.findall(".//GROUP")
            if (el.attrib.get("NAME") or el.findtext("NAME") or "").strip()
        ]
        ledgers = [
            {
                "master_type": "ledger",
                "name": (el.attrib.get("NAME") or el.findtext("NAME") or "").strip(),
                "parent_name": (el.findtext("PARENT") or "").strip() or None,
                "guid": (el.findtext("GUID") or "").strip() or None,
                "gstin": (el.findtext("PARTYGSTIN") or "").strip() or None,
                "opening_balance": _safe_tally_decimal_str(el.findtext("OPENINGBALANCE")),
            }
            for el in root.findall(".//LEDGER")
            if (el.attrib.get("NAME") or el.findtext("NAME") or "").strip()
        ]
        stock_items = [
            {
                "master_type": "stock_item",
                "name": (el.attrib.get("NAME") or el.findtext("NAME") or "").strip(),
                "parent_name": (el.findtext("PARENT") or "").strip() or None,
                "guid": (el.findtext("GUID") or "").strip() or None,
                "base_units": (el.findtext("BASEUNITS") or "").strip() or None,
            }
            for el in root.findall(".//STOCKITEM")
            if (el.attrib.get("NAME") or el.findtext("NAME") or "").strip()
        ]
        return {"groups": groups, "ledgers": ledgers, "stock_items": stock_items}

    if operation in (
        TallyCommandType.FETCH_OUTSTANDING_RECEIVABLES,
        TallyCommandType.FETCH_OUTSTANDING_PAYABLES,
    ):
        bills: list[dict[str, Any]] = []
        for bill in root.findall(".//BILL"):
            bills.append(
                {
                    "bill_ref": (
                        bill.findtext("BILLNAME") or bill.attrib.get("NAME") or ""
                    ).strip(),
                    "party_name": (bill.findtext("BILLPARTY") or "").strip(),
                    "bill_date": (bill.findtext("BILLDATE") or "").strip() or None,
                    "due_date": (bill.findtext("BILLDUE") or "").strip() or None,
                    "pending_amount": _safe_tally_decimal_str(bill.findtext("BILLCL")),
                }
            )
        if not bills:
            current_bill: dict[str, Any] | None = None
            for elem in root.iter():
                if elem.tag == "BILLFIXED":
                    if current_bill and current_bill.get("bill_ref"):
                        bills.append(current_bill)
                    current_bill = {
                        "bill_ref": (elem.findtext("BILLREF") or "").strip(),
                        "party_name": (elem.findtext("BILLPARTY") or "").strip(),
                        "bill_date": (elem.findtext("BILLDATE") or "").strip() or None,
                        "due_date": None,
                        "pending_amount": "0",
                    }
                elif current_bill is not None:
                    if elem.tag == "BILLCL":
                        amt_val = Decimal(_safe_tally_decimal_str(elem.text))
                        current_bill["pending_amount"] = str(abs(amt_val))
                    elif elem.tag == "BILLDUE":
                        current_bill["due_date"] = (elem.text or "").strip() or None
            if current_bill and current_bill.get("bill_ref"):
                bills.append(current_bill)
        return {"bills": bills}

    vouchers: list[dict[str, Any]] = []
    for vch in root.findall(".//VOUCHER"):
        entries: list[dict[str, Any]] = []
        ledger_nodes = vch.findall(".//ALLLEDGERENTRIES.LIST") or vch.findall(
            ".//LEDGERENTRIES.LIST"
        )
        for entry in ledger_nodes:
            amt_raw = _safe_tally_decimal_str(entry.findtext("AMOUNT"))
            amt = Decimal(amt_raw)
            entries.append(
                {
                    "ledger_name": (entry.findtext("LEDGERNAME") or "").strip(),
                    "amount": str(abs(amt)),
                    "is_debit": amt < 0
                    or (entry.findtext("ISDEEMEDPOSITIVE") or "").lower() == "yes",
                }
            )
        vouchers.append(
            {
                "voucher_type": (
                    vch.findtext("VOUCHERTYPENAME") or vch.attrib.get("VCHTYPE") or ""
                ).strip(),
                "voucher_number": (vch.findtext("VOUCHERNUMBER") or "").strip() or None,
                "external_reference": (
                    vch.findtext("REFERENCE") or vch.findtext("VOUCHERNUMBER") or ""
                ).strip(),
                "voucher_date": (vch.findtext("DATE") or "").strip(),
                "party_ledger_name": (vch.findtext("PARTYLEDGERNAME") or "").strip() or None,
                "narration": (vch.findtext("NARRATION") or "").strip() or None,
                "guid": (vch.findtext("GUID") or "").strip() or None,
                "entries": entries,
            }
        )
    return {"vouchers": vouchers}


def parse_tally_import_response_xml(xml_text: str) -> dict[str, Any]:
    """Parse Tally Import Data XML response to determine creation status or line errors."""
    root = _parse_xml_safely(xml_text)
    created = int((root.findtext(".//CREATED") or "0").strip() or "0")
    altered = int((root.findtext(".//ALTERED") or "0").strip() or "0")
    errors = int((root.findtext(".//ERRORS") or "0").strip() or "0")
    exceptions = int((root.findtext(".//EXCEPTIONS") or "0").strip() or "0")
    line_error = (root.findtext(".//LINEERROR") or "").strip() or None
    last_vch_id = (root.findtext(".//LASTVCHID") or "").strip() or None
    guid = (root.findtext(".//GUID") or "").strip() or None

    return {
        "created": created,
        "altered": altered,
        "errors": errors,
        "exceptions": exceptions,
        "line_error": line_error,
        "last_vch_id": last_vch_id,
        "guid": guid,
        "success": (
            errors == 0 and exceptions == 0 and line_error is None and (created > 0 or altered > 0)
        ),
    }
