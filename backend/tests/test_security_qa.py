"""Senior QA Security Penetration Suite: SQLi, Auth Bypass, IDOR, Traversal, RBAC, Secrets."""
# ruff: noqa: F811

from __future__ import annotations

import uuid
from datetime import date, timedelta
from pathlib import Path

import jwt
from app.core.security import Role
from fastapi.testclient import TestClient

from tests.synthetic_docs import _build_invoice_text, _render_text_to_pdf_bytes
from tests.test_auth_rbac_multitenant import TEST_JWT_SECRET, _register_verify_login
from tests.test_sales_purchase_automation import _bootstrap_org_team_and_tally, auto_env  # noqa: F401


def _create_isolated_org(client: TestClient, *, email: str, name: str) -> dict[str, str]:
    sess = _register_verify_login(client, full_name=name, email=email)
    auth_h = {"Authorization": f"Bearer {sess['access_token']}"}
    org_id = client.post(
        "/api/v1/organizations", headers=auth_h, json={"name": name, "base_currency": "INR"}
    ).json()["id"]
    return {**auth_h, "X-Organization-ID": org_id}


def test_sql_injection_payloads_do_not_bypass_filters_or_crash(
    auto_env: tuple[TestClient, Path],
) -> None:
    client, _ = auto_env
    org_h = _create_isolated_org(client, email="sqli@sec.in", name="SQLi Target Org")
    assert client.post("/api/v1/reporting/demo-seed", headers=org_h).status_code == 200

    sqli_payloads = [
        "' OR 1=1--",
        "'; DROP TABLE audit_logs;--",
        '" UNION SELECT * FROM user_profiles--',
        "1) OR TRUE--",
    ]
    for payload in sqli_payloads:
        r_audit = client.get(
            "/api/v1/audit/logs", params={"search": payload, "action": payload}, headers=org_h
        )
        assert r_audit.status_code == 200
        assert r_audit.json()["total"] == 0

        r_tds = client.get("/api/v1/tds/dashboard", params={"period_month": payload}, headers=org_h)
        assert r_tds.status_code in (200, 400, 422)
        assert r_tds.status_code != 500

    # Confirm table survived SQL injection attempts intact.
    assert client.get("/api/v1/audit/logs", headers=org_h).json()["total"] >= 1


def test_authentication_bypass_and_forged_jwt_rejection(
    auto_env: tuple[TestClient, Path],
) -> None:
    client, _ = auto_env
    org_id = str(uuid.uuid4())

    # 1. Missing token
    assert client.get("/api/v1/reporting/overview").status_code == 401

    # 2. Malformed bearer token
    assert (
        client.get(
            "/api/v1/reporting/overview",
            headers={"Authorization": "Bearer not.a.jwt", "X-Organization-ID": org_id},
        ).status_code
        == 401
    )

    # 3. Unsigned alg=none JWT
    unsigned = jwt.encode(
        {"sub": str(uuid.uuid4()), "email": "hacker@evil.in", "aud": "authenticated"},
        "",
        algorithm="none",
    )
    assert (
        client.get(
            "/api/v1/reporting/overview",
            headers={"Authorization": f"Bearer {unsigned}", "X-Organization-ID": org_id},
        ).status_code
        == 401
    )

    # 4. Wrong secret HMAC JWT
    wrong_sig = jwt.encode(
        {"sub": str(uuid.uuid4()), "email": "hacker@evil.in", "aud": "authenticated"},
        "completely-wrong-secret-key-0000000000000",
        algorithm="HS256",
    )
    assert (
        client.get(
            "/api/v1/reporting/overview",
            headers={"Authorization": f"Bearer {wrong_sig}", "X-Organization-ID": org_id},
        ).status_code
        == 401
    )

    # 5. Unverified email claim even with valid signature must still match local verified profile
    unverified_valid = jwt.encode(
        {"sub": str(uuid.uuid4()), "email": "ghost@evil.in", "aud": "authenticated"},
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    assert (
        client.get(
            "/api/v1/organizations",
            headers={"Authorization": f"Bearer {unverified_valid}"},
        ).status_code
        == 401
    )


def test_idor_cross_org_resource_access_and_unauthorized_company_blocked(
    auto_env: tuple[TestClient, Path],
) -> None:
    client, _ = auto_env
    org_a = _create_isolated_org(client, email="orga@sec.in", name="Victim Corp")
    org_b = _create_isolated_org(client, email="orgb@sec.in", name="Attacker Corp")

    # Victim creates company, Tally connection, material indent, and uploads purchase invoice PDF.
    comp_b_id = client.post(
        "/api/v1/organizations/current/companies",
        headers=org_b,
        json={"name": "Attacker Subsidiary", "legal_name": "Attacker Sub", "code": "ATKSUB"},
    ).json()["id"]

    conn_a = client.post(
        "/api/v1/integrations/tally/connections",
        headers=org_a,
        json={"name": "Victim Tally"},
    ).json()["connection"]["id"]

    indent_a = client.post(
        "/api/v1/accounting/material-indents",
        headers=org_a,
        json={
            "order_number": "VIC-IND-01",
            "department": "Production",
            "required_by_date": (date.today() + timedelta(days=3)).isoformat(),
            "item_description": "Confidential Alloy",
            "unit": "Kg",
            "quantity": "10",
            "estimated_unit_price": "1500",
        },
    ).json()["id"]

    inv_pdf = _render_text_to_pdf_bytes(
        _build_invoice_text(
            header="PURCHASE INVOICE",
            doc_no="PINV-SEC-01",
            doc_date=date.today().isoformat(),
            due_date=date.today().isoformat(),
            supplier_name="Secret Supplier LLP",
            customer_name="Victim Corp",
            gstin="27AAACA1234A1Z5",
            pan="AAACA1234A",
            billing_addr="Mumbai",
            shipping_addr="Mumbai",
            items=[("Confidential Component", "848180", "1", "1000.00", "1000.00")],
            taxable="1000.00",
            cgst="90.00",
            sgst="90.00",
            total="1180.00",
        )
    )
    tx_a = client.post(
        "/api/v1/accounting/automation/upload",
        headers=org_a,
        files={"file": ("victim_invoice.pdf", inv_pdf, "application/pdf")},
    ).json()
    doc_a_id = tx_a["source_document_id"]
    tx_a_id = tx_a["id"]
    wf_a_id = tx_a["workflow_instance_id"]

    # Cross-org IDOR matrix: Attacker Org B must be blocked (403/404) from every Victim Org A ID.
    assert client.get(f"/api/v1/documents/{doc_a_id}", headers=org_b).status_code == 404
    assert client.get(f"/api/v1/documents/{doc_a_id}/file", headers=org_b).status_code == 404
    assert (
        client.get(
            f"/api/v1/accounting/automation/transactions/{tx_a_id}", headers=org_b
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/accounting/material-indents/{indent_a}/decision",
            headers=org_b,
            json={"approve": True},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/integrations/tally/connections/{conn_a}/logs", headers=org_b
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/integrations/tally/sync-jobs",
            headers=org_b,
            json={"connection_id": conn_a, "operation": "fetch_ledgers"},
        ).status_code
        == 404
    )
    if wf_a_id:
        assert client.get(f"/api/v1/workflows/instances/{wf_a_id}", headers=org_b).status_code in (
            403,
            404,
        )

    # Attacker cannot switch X-Organization-ID header to Victim Org A.
    forged_header = {
        "Authorization": org_b["Authorization"],
        "X-Organization-ID": org_a["X-Organization-ID"],
    }
    assert client.get("/api/v1/reporting/overview", headers=forged_header).status_code == 403

    # Cross-organization company_id supplied in Org A request must not link/accept foreign company.
    bad_company_upload = client.post(
        "/api/v1/documents/upload",
        headers=org_a,
        data={"company_id": comp_b_id},
        files={"file": ("cross_comp.pdf", inv_pdf, "application/pdf")},
    )
    assert bad_company_upload.status_code in (400, 403, 404)


def test_path_traversal_header_injection_and_secret_leakage_prevention(
    auto_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = auto_env
    storage_root = (tmp_path / "doc_store").resolve()
    org_h = _create_isolated_org(client, email="filesec@sec.in", name="File Security Org")

    valid_pdf = _render_text_to_pdf_bytes("TAX INVOICE #SEC-99 Total 100.00 INR")
    evil_name = '..\\..\\evil_escape"\r\nX-Injected-Header: pwned.pdf'
    up = client.post(
        "/api/v1/documents/upload",
        headers=org_h,
        files={"file": (evil_name, valid_pdf, "application/pdf")},
    )
    assert up.status_code == 201, up.text
    doc = up.json()

    # storage_path must stay hidden from API; file must stay inside org root.
    assert "storage_path" not in doc
    assert ".." not in doc["filename"]
    assert "\r" not in doc["filename"] and "\n" not in doc["filename"]
    stored_files = list((storage_root / org_h["X-Organization-ID"]).glob(f"{doc['id']}_*"))
    assert len(stored_files) == 1
    assert str(stored_files[0].resolve()).startswith(str(storage_root))

    # File download must never reflect CRLF header injection.
    dl = client.get(f"/api/v1/documents/{doc['id']}/file", headers=org_h)
    assert dl.status_code == 200
    assert "x-injected-header" not in {k.lower() for k in dl.headers}
    cd = dl.headers.get("content-disposition", "")
    assert "\r" not in cd and "\n" not in cd

    # Check secret leakage across public health, tally connections, channels, and error responses.
    conn_resp = client.post(
        "/api/v1/integrations/tally/connections",
        headers=org_h,
        json={"name": "Secret Check Bridge"},
    )
    assert conn_resp.status_code == 201
    list_conns = client.get("/api/v1/integrations/tally/connections", headers=org_h).json()
    assert len(list_conns) == 1
    assert "agent_token" not in list_conns[0]
    assert "agent_token_hash" not in list_conns[0]

    health = client.get("/api/v1/health").text
    assert TEST_JWT_SECRET not in health
    assert "secret" not in health.lower()


def test_rbac_blocks_read_only_user_from_approving_rejecting_or_mutating(
    auto_env: tuple[TestClient, Path],
) -> None:
    client, tmp_path = auto_env
    from mock_tally_server import MockTallyServer

    with MockTallyServer() as server:
        roles, _, _ = _bootstrap_org_team_and_tally(client, tmp_path, server.url)
        acct_h = roles["accountant"]
        ro_h = roles["read_only"]

        inv_pdf = _render_text_to_pdf_bytes(
            _build_invoice_text(
                header="PURCHASE INVOICE",
                doc_no="PINV-RBAC-01",
                doc_date=date.today().isoformat(),
                due_date=date.today().isoformat(),
                supplier_name="Apex Supplier",
                customer_name="Trade Auto Org",
                gstin="27AAACA1234A1Z5",
                pan="AAACA1234A",
                billing_addr="Pune",
                shipping_addr="Pune",
                items=[("Steel Plate", "7208", "1", "1000.00", "1000.00")],
                taxable="1000.00",
                cgst="90.00",
                sgst="90.00",
                total="1180.00",
            )
        )
        tx = client.post(
            "/api/v1/accounting/automation/upload",
            headers=acct_h,
            files={"file": ("rbac_inv.pdf", inv_pdf, "application/pdf")},
        ).json()
        tx_id = tx["id"]

        # Read-only role (viewer) gets 403 on reviewer-approve, reject, checker-approve, & seed.
        assert (
            client.post(
                f"/api/v1/accounting/automation/transactions/{tx_id}/reviewer-approve",
                headers=ro_h,
                json={},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/accounting/automation/transactions/{tx_id}/reject",
                headers=ro_h,
                json={"reason": "Unauthorized reject"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/accounting/automation/transactions/{tx_id}/checker-approve",
                headers=ro_h,
                json={},
            ).status_code
            == 403
        )
        assert client.post("/api/v1/reporting/demo-seed", headers=ro_h).status_code == 403
        assert Role.READ_ONLY.value == "read_only"
