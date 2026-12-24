"""Mock Tally Prime HTTP/XML server with synthetic accounting data and fault injection."""
# ruff: noqa: E501

from __future__ import annotations

import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class MockTallyState:
    """In-memory synthetic Tally company, masters, vouchers, and fault-injection controls."""

    company_name: str = "FinPilot Synthetic Traders Pvt Ltd"
    company_guid: str = "tally-comp-guid-001"
    tally_version: str = "TallyPrime 4.1"
    fail_next_n_requests: int = 0
    delay_seconds: float = 0.0
    drop_next_connection: bool = False
    request_count: int = 0
    seen_references: set[str] = field(default_factory=set)
    imported_vouchers: list[dict[str, Any]] = field(default_factory=list)
    created_ledgers: list[dict[str, Any]] = field(default_factory=list)
    created_stock_items: list[dict[str, Any]] = field(default_factory=list)


def _company_xml(state: MockTallyState) -> str:
    return (
        "<ENVELOPE>"
        f"<TALLYVERSION>{state.tally_version}</TALLYVERSION>"
        "<BODY><DATA><COLLECTION>"
        f'<COMPANY NAME="{state.company_name}">'
        f"<NAME>{state.company_name}</NAME>"
        f"<GUID>{state.company_guid}</GUID>"
        "<STARTINGFROM>20260401</STARTINGFROM>"
        "<BOOKSFROM>20260401</BOOKSFROM>"
        "</COMPANY>"
        "</COLLECTION></DATA></BODY></ENVELOPE>"
    )


def _masters_xml(subtype: str | None, state: MockTallyState | None = None) -> str:
    groups = (
        '<GROUP NAME="Sundry Debtors"><PARENT>Current Assets</PARENT><ISREVENUE>No</ISREVENUE></GROUP>'
        '<GROUP NAME="Sundry Creditors"><PARENT>Current Liabilities</PARENT><ISREVENUE>No</ISREVENUE></GROUP>'
        '<GROUP NAME="Sales Accounts"><PARENT>Primary</PARENT><ISREVENUE>Yes</ISREVENUE></GROUP>'
        '<GROUP NAME="Purchase Accounts"><PARENT>Primary</PARENT><ISREVENUE>Yes</ISREVENUE></GROUP>'
        '<GROUP NAME="Bank Accounts"><PARENT>Current Assets</PARENT><ISREVENUE>No</ISREVENUE></GROUP>'
        '<GROUP NAME="Duties &amp; Taxes"><PARENT>Current Liabilities</PARENT><ISREVENUE>No</ISREVENUE></GROUP>'
        '<GROUP NAME="Indirect Expenses"><PARENT>Primary</PARENT><ISREVENUE>Yes</ISREVENUE></GROUP>'
    )
    ledgers = (
        '<LEDGER NAME="Acme Customer Ltd"><PARENT>Sundry Debtors</PARENT><PARTYGSTIN>27AAACA1234A1Z5</PARTYGSTIN><OPENINGBALANCE>25000.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Beta Vendor LLP"><PARENT>Sundry Creditors</PARENT><PARTYGSTIN>29AAACB5678B1Z2</PARTYGSTIN><OPENINGBALANCE>-15000.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Sales Account"><PARENT>Sales Accounts</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Purchase Account"><PARENT>Purchase Accounts</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="HDFC Bank"><PARENT>Bank Accounts</PARENT><OPENINGBALANCE>120000.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Cash"><PARENT>Cash-in-Hand</PARENT><OPENINGBALANCE>5000.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Petty Cash"><PARENT>Cash-in-Hand</PARENT><OPENINGBALANCE>12000.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Office Rent"><PARENT>Indirect Expenses</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Electricity Expenses"><PARENT>Indirect Expenses</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Telephone &amp; Internet"><PARENT>Indirect Expenses</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Repairs &amp; Maintenance"><PARENT>Indirect Expenses</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Travelling Expenses"><PARENT>Indirect Expenses</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Printing &amp; Stationery"><PARENT>Indirect Expenses</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Output CGST"><PARENT>Duties &amp; Taxes</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Output SGST"><PARENT>Duties &amp; Taxes</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Output IGST"><PARENT>Duties &amp; Taxes</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Input CGST"><PARENT>Duties &amp; Taxes</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
        '<LEDGER NAME="Input SGST"><PARENT>Duties &amp; Taxes</PARENT><OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>'
    )
    if state is not None:
        for extra in state.created_ledgers:
            gstin_tag = f"<PARTYGSTIN>{extra['gstin']}</PARTYGSTIN>" if extra.get("gstin") else ""
            ledgers += (
                f'<LEDGER NAME="{extra["name"]}">'
                f"<PARENT>{extra['parent_name']}</PARENT>"
                f"{gstin_tag}"
                "<OPENINGBALANCE>0.00</OPENINGBALANCE></LEDGER>"
            )
    stock = (
        '<STOCKITEM NAME="Industrial Widget A"><PARENT>Primary</PARENT><BASEUNITS>Nos</BASEUNITS></STOCKITEM>'
        '<STOCKITEM NAME="Copper Busbar B"><PARENT>Primary</PARENT><BASEUNITS>Kgs</BASEUNITS></STOCKITEM>'
    )
    if state is not None:
        for extra_item in state.created_stock_items:
            stock += (
                f'<STOCKITEM NAME="{extra_item["name"]}"><PARENT>Primary</PARENT>'
                f"<BASEUNITS>{extra_item.get('unit', 'Nos')}</BASEUNITS></STOCKITEM>"
            )

    body = ""
    if subtype == "Group":
        body = groups
    elif subtype == "Ledger":
        body = ledgers
    elif subtype == "StockItem":
        body = stock
    else:
        body = groups + ledgers + stock
    return f"<ENVELOPE><BODY><DATA>{body}</DATA></BODY></ENVELOPE>"


def _daybook_xml(vch_type: str | None) -> str:
    samples = {
        "Sales": (
            '<VOUCHER VCHTYPE="Sales">'
            "<DATE>20261110</DATE><VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>"
            "<VOUCHERNUMBER>SLS-001</VOUCHERNUMBER><REFERENCE>SYN-SLS-001</REFERENCE>"
            "<PARTYLEDGERNAME>Acme Customer Ltd</PARTYLEDGERNAME><GUID>vch-guid-sls-1</GUID>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Acme Customer Ltd</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-11800.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Sales Account</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>10000.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Output CGST</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>900.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Output SGST</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>900.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "</VOUCHER>"
        ),
        "Purchase": (
            '<VOUCHER VCHTYPE="Purchase">'
            "<DATE>20261111</DATE><VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME>"
            "<VOUCHERNUMBER>PUR-001</VOUCHERNUMBER><REFERENCE>SYN-PUR-001</REFERENCE>"
            "<PARTYLEDGERNAME>Beta Vendor LLP</PARTYLEDGERNAME><GUID>vch-guid-pur-1</GUID>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Purchase Account</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-5000.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Beta Vendor LLP</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>5000.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "</VOUCHER>"
        ),
        "Journal": (
            '<VOUCHER VCHTYPE="Journal">'
            "<DATE>20261112</DATE><VOUCHERTYPENAME>Journal</VOUCHERTYPENAME>"
            "<VOUCHERNUMBER>JRN-001</VOUCHERNUMBER><REFERENCE>SYN-JRN-001</REFERENCE><GUID>vch-guid-jrn-1</GUID>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Office Rent</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-2000.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>HDFC Bank</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>2000.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "</VOUCHER>"
        ),
        "Payment": (
            '<VOUCHER VCHTYPE="Payment">'
            "<DATE>20261113</DATE><VOUCHERTYPENAME>Payment</VOUCHERTYPENAME>"
            "<VOUCHERNUMBER>PAY-001</VOUCHERNUMBER><REFERENCE>SYN-PAY-001</REFERENCE><GUID>vch-guid-pay-1</GUID>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Beta Vendor LLP</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-5000.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>HDFC Bank</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>5000.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "</VOUCHER>"
        ),
        "Receipt": (
            '<VOUCHER VCHTYPE="Receipt">'
            "<DATE>20261114</DATE><VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME>"
            "<VOUCHERNUMBER>RCP-001</VOUCHERNUMBER><REFERENCE>SYN-RCP-001</REFERENCE><GUID>vch-guid-rcp-1</GUID>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>HDFC Bank</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-11800.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Acme Customer Ltd</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>11800.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "</VOUCHER>"
        ),
    }
    content = samples.get(vch_type or "Sales", "")
    return f"<ENVELOPE><BODY><DATA>{content}</DATA></BODY></ENVELOPE>"


def _bills_xml(report_name: str) -> str:
    if report_name == "Bills Receivable":
        bill = (
            "<BILL><BILLNAME>SYN-SLS-002</BILLNAME><BILLPARTY>Acme Customer Ltd</BILLPARTY>"
            "<BILLDATE>20261101</BILLDATE><BILLDUE>20261201</BILLDUE><BILLCL>25000.00</BILLCL></BILL>"
        )
    else:
        bill = (
            "<BILL><BILLNAME>SYN-PUR-002</BILLNAME><BILLPARTY>Beta Vendor LLP</BILLPARTY>"
            "<BILLDATE>20261102</BILLDATE><BILLDUE>20261202</BILLDUE><BILLCL>15000.00</BILLCL></BILL>"
        )
    return f"<ENVELOPE><BODY><DATA>{bill}</DATA></BODY></ENVELOPE>"


class MockTallyServer:
    """Thread-backed local HTTP server emulating Tally Prime's XML endpoint."""

    def __init__(self, state: MockTallyState | None = None) -> None:
        self.state = state or MockTallyState()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                parent.state.request_count += 1

                if parent.state.drop_next_connection:
                    parent.state.drop_next_connection = False
                    self.connection.close()
                    return

                if parent.state.delay_seconds > 0:
                    time.sleep(parent.state.delay_seconds)

                if parent.state.fail_next_n_requests > 0:
                    parent.state.fail_next_n_requests -= 1
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(b"Tally busy")
                    return

                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length).decode("utf-8")
                root = ET.fromstring(raw_body)
                tally_req = (root.findtext(".//TALLYREQUEST") or "").strip()

                if tally_req in ("Export Data", "Export"):
                    report = (
                        root.findtext(".//REPORTNAME") or root.findtext(".//ID") or ""
                    ).strip()
                    if report == "List of Companies":
                        xml_out = _company_xml(parent.state)
                    elif report == "List of Accounts":
                        acct_type = (root.findtext(".//ACCOUNTTYPE") or "").strip() or None
                        xml_out = _masters_xml(acct_type, parent.state)
                    elif report == "Day Book":
                        vch_type = (root.findtext(".//VOUCHERTYPENAME") or "").strip() or None
                        xml_out = _daybook_xml(vch_type)
                    elif report in ("Bills Receivable", "Bills Payable"):
                        xml_out = _bills_xml(report)
                    else:
                        xml_out = "<ENVELOPE><BODY><DATA></DATA></BODY></ENVELOPE>"
                elif tally_req == "Import Data":
                    report = (root.findtext(".//REPORTNAME") or "").strip()
                    if report == "All Masters":
                        ledger_els = root.findall(".//LEDGER")
                        for el in ledger_els:
                            lname = (el.attrib.get("NAME") or el.findtext("NAME") or "").strip()
                            lparent = (el.findtext("PARENT") or "Sundry Debtors").strip()
                            lgstin = (el.findtext("PARTYGSTIN") or "").strip() or None
                            if lname and not any(
                                x["name"].lower() == lname.lower()
                                for x in parent.state.created_ledgers
                            ):
                                parent.state.created_ledgers.append(
                                    {
                                        "name": lname,
                                        "parent_name": lparent,
                                        "gstin": lgstin,
                                    }
                                )
                        stock_els = root.findall(".//STOCKITEM")
                        for el in stock_els:
                            sname = (el.attrib.get("NAME") or el.findtext("NAME") or "").strip()
                            sunit = (el.findtext("BASEUNITS") or "Nos").strip()
                            if sname and not any(
                                x["name"].lower() == sname.lower()
                                for x in parent.state.created_stock_items
                            ):
                                parent.state.created_stock_items.append(
                                    {"name": sname, "unit": sunit}
                                )
                        total_created = len(ledger_els) + len(stock_els)
                        xml_out = (
                            f"<RESPONSE><CREATED>{total_created}</CREATED>"
                            "<ALTERED>0</ALTERED><ERRORS>0</ERRORS></RESPONSE>"
                        )
                    else:
                        vch = root.find(".//VOUCHER")
                        ref = (vch.findtext("REFERENCE") or "").strip() if vch is not None else ""
                        vch_type = (
                            (vch.findtext("VOUCHERTYPENAME") or "").strip()
                            if vch is not None
                            else ""
                        )
                        if ref and ref in parent.state.seen_references:
                            xml_out = (
                                "<RESPONSE><CREATED>0</CREATED><ALTERED>0</ALTERED>"
                                "<ERRORS>1</ERRORS>"
                                "<LINEERROR>Duplicate voucher reference in Tally</LINEERROR>"
                                "</RESPONSE>"
                            )
                        else:
                            if ref:
                                parent.state.seen_references.add(ref)
                            guid = f"tally-vch-{uuid.uuid4().hex[:10]}"
                            vch_id = str(1000 + len(parent.state.imported_vouchers) + 1)
                            parent.state.imported_vouchers.append(
                                {"reference": ref, "voucher_type": vch_type, "guid": guid}
                            )
                            xml_out = (
                                "<RESPONSE><CREATED>1</CREATED><ALTERED>0</ALTERED>"
                                f"<ERRORS>0</ERRORS><LASTVCHID>{vch_id}</LASTVCHID>"
                                f"<GUID>{guid}</GUID></RESPONSE>"
                            )
                else:
                    xml_out = (
                        "<RESPONSE><CREATED>0</CREATED><ERRORS>1</ERRORS>"
                        "<LINEERROR>Unsupported TALLYREQUEST</LINEERROR></RESPONSE>"
                    )

                encoded = xml_out.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def start(self) -> MockTallyServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> MockTallyServer:
        return self.start()

    def __exit__(self, *args: object) -> None:
        self.stop()
