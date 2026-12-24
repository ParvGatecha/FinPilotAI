# Tally Prime Integration Architecture & Assumptions

## 1. Architecture Overview

FinPilot AI connects to Tally Prime running on a customer's local Windows machine using an **outbound-only agent pattern**:

```text
[Local Windows Host]                              [FinPilot Cloud]
  Tally Prime (http://127.0.0.1:9000)  <--XML-->  tally-agent  --HTTPS (outbound)-->  FastAPI /integrations/tally/*
                                                                                        └─> PostgreSQL (RLS)
```

- **No Inbound Exposure**: Tally Prime's HTTP/XML server stays bound to `127.0.0.1:9000` (or LAN) and is never exposed to the public internet.
- **Credential Security**:
  - Cloud generates a one-time `agent_token` (`fpt_...`), persists only its SHA-256 hash (`agent_token_hash`) in `tally_connections`, and never stores plaintext tokens.
  - Local Windows agent loads `FINPILOT_AGENT_TOKEN` via `SecretStr` from environment variables (and provides Windows DPAPI helpers `dpapi_protect` / `dpapi_unprotect` in `tally_agent.config` for local encrypted token storage) and redacts secrets from local JSONL logs.
- **Strict Operation Allowlist**: Both cloud (`TallyCommandType`) and local agent (`ALLOWED_OPERATIONS`) enforce an explicit allowlist of 12 read operations and 7 write voucher operations.

---

## 2. Human-in-the-Loop Approval & Idempotency

1. Creating an outbound voucher (`POST /api/v1/integrations/tally/vouchers`) runs the deterministic **Voucher Validation Layer**:
   - Ledger existence verified against synced `tally_masters` (`master_type == "ledger"`).
   - Debit/credit sum equality verified with exact `decimal.Decimal` (`round_ledger`).
   - Voucher date bounds (`1900-01-01` to `today + 30 days`).
   - Positive amounts matching `total_amount`.
   - GST rules (`place_of_supply`, 15-character GSTIN format, intra-state `CGST == SGST` or inter-state `IGST > 0`).
   - Duplicate `external_reference` rejection (`409 Conflict`).
2. Vouchers remain in `draft` / `pending_approval` and **cannot** be posted without an `ApprovalRequest` in `APPROVED` status (`validate_approval_for_posting`).
3. Queuing (`POST /api/v1/integrations/tally/vouchers/{id}/queue-post`) requires an `Idempotency-Key` header backed by `idempotency_records`, preventing duplicate Tally jobs on client/network retries.

---

## 3. Tally Prime Integration Assumptions & Real-Installation Verification Checklist

Because tests in this repository run against a synthetic Mock Tally HTTP/XML server (`tally-agent/tests/mock_tally_server.py`), the following Tally Prime XML behaviors and TDL details **must be verified against a live Tally Prime installation** (TallyPrime 3.x / 4.x+) before production rollout:

1. **Gateway / XML Port & Encoding**:
   - Assumes Tally Prime is configured with `Enable ODBC / XML Server = Yes` on port `9000` (default) accepting `POST` XML over HTTP (`UTF-8` or `UTF-16` depending on Tally Prime build/TDL configuration). Live Tally installations sometimes respond in `UTF-16 LE` with XML encoding headers; `LocalTallyClient` should be verified against the customer's exact TallyPrime release.
2. **TDL Report Names & Static Variables**:
   - Read envelopes use standard built-in report names (`List of Companies`, `List of Accounts`, `Day Book`, `Bills Receivable`, `Bills Payable`) with `<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>` and `<SVCURRENTCOMPANY>`.
   - Real Tally Prime `List of Accounts` / `Day Book` filtering by `<ACCOUNTTYPE>` and `<VOUCHERTYPENAME>` can vary across TallyPrime Edit Log / Gold / Silver editions; custom TDL Collection requests (`<TALLYREQUEST>Export Data</TALLYREQUEST>` with custom `<TDL><TDLMESSAGE><COLLECTION>`) are recommended in production for large ledgers/daybooks to paginate and avoid timeouts.
3. **Sign Convention & Voucher Import Tags**:
   - Generated import XML uses Tally's standard `ALLLEDGERENTRIES.LIST` convention where `ISDEEMEDPOSITIVE=Yes` carries a negative `<AMOUNT>` (Debit) and `ISDEEMEDPOSITIVE=No` carries a positive `<AMOUNT>` (Credit).
   - Inventory-enabled vouchers (`Sales`/`Purchase` with stock item allocations, batch/godown details, e-Invoice IRN, or TCS/TDS allocations) require `<ALLINVENTORYENTRIES.LIST>` / `<BILLALLOCATIONS.LIST>` / `<GST.LIST>` sub-tags matching the customer's Tally company feature toggles (`F11` GST / Inventory / Bill-by-Bill settings).
4. **Duplicate Prevention Inside Tally**:
   - The integration embeds `<REFERENCE>` and `<FINPILOTIDEMPOTENCYKEY>` (custom UDF tag). On a real Tally Prime server, `<FINPILOTIDEMPOTENCYKEY>` requires a small TDL UDF schema definition if you want Tally itself to query/index by that UDF; otherwise Tally's native `<GUID>` / `<REMOTEID>` / voucher numbering behavior (`Prevent Duplicates` in Voucher Type configuration) governs Tally-side deduplication.
5. **Multi-Company Selection**:
   - `<SVCURRENTCOMPANY>` requires the exact company name loaded in Tally Prime. If multiple companies with similar names are open, verify company selection via GUID or ensure only the target company is active/selected in Tally.
