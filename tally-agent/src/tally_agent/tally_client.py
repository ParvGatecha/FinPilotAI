"""Local HTTP/XML client for Tally Prime with timeouts, retries, and company detection."""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import httpx

COMPANY_INFO_XML = """<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>List of Companies</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
    </DESC>
  </BODY>
</ENVELOPE>"""


@dataclass(frozen=True)
class TallyExecutionResult:
    """Result returned by LocalTallyClient after retries and XML exchange."""

    success: bool
    raw_xml: str | None
    attempts_used: int
    duration_ms: int
    error_message: str | None = None


@dataclass(frozen=True)
class TallyCompanyIdentity:
    """Identified local Tally Prime status and active company metadata."""

    reachable: bool
    company_name: str | None = None
    company_guid: str | None = None
    tally_version: str | None = None
    error_message: str | None = None


class LocalTallyClient:
    """Communicates exclusively with Tally Prime on localhost HTTP/XML."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float = 10.0,
        max_retries: int = 3,
        backoff_seconds: float = 0.5,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(1, max_retries)
        self.backoff_seconds = backoff_seconds
        self._transport = transport

    def send_xml(self, xml_payload: str) -> TallyExecutionResult:
        """Send an XML envelope to Tally Prime with bounded retries on transient faults."""
        started = time.perf_counter()
        last_error: str | None = None

        for attempt in range(1, self.max_retries + 1):
            try:
                with httpx.Client(
                    timeout=httpx.Timeout(self.timeout_seconds),
                    transport=self._transport,
                ) as client:
                    response = client.post(
                        self.base_url,
                        content=xml_payload.encode("utf-8"),
                        headers={"Content-Type": "application/xml"},
                    )
                if response.status_code >= 500:
                    last_error = f"Tally returned HTTP {response.status_code}"
                else:
                    duration_ms = int((time.perf_counter() - started) * 1000)
                    return TallyExecutionResult(
                        success=True,
                        raw_xml=response.text,
                        attempts_used=attempt,
                        duration_ms=duration_ms,
                    )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            except httpx.HTTPError as exc:
                duration_ms = int((time.perf_counter() - started) * 1000)
                return TallyExecutionResult(
                    success=False,
                    raw_xml=None,
                    attempts_used=attempt,
                    duration_ms=duration_ms,
                    error_message=str(exc),
                )

            if attempt < self.max_retries:
                time.sleep(self.backoff_seconds * (2 ** (attempt - 1)))

        duration_ms = int((time.perf_counter() - started) * 1000)
        return TallyExecutionResult(
            success=False,
            raw_xml=None,
            attempts_used=self.max_retries,
            duration_ms=duration_ms,
            error_message=last_error or "Tally request failed after retries.",
        )

    def identify_company(self) -> TallyCompanyIdentity:
        """Probe Tally HTTP/XML interface and extract active company metadata."""
        res = self.send_xml(COMPANY_INFO_XML)
        if not res.success or not res.raw_xml:
            return TallyCompanyIdentity(reachable=False, error_message=res.error_message)

        try:
            root = ET.fromstring(res.raw_xml)
        except ET.ParseError as exc:
            return TallyCompanyIdentity(
                reachable=True,
                error_message=f"Unable to parse company XML: {exc}",
            )

        comp = next(
            (
                el
                for el in root.findall(".//COMPANY")
                if (el.findtext("NAME") or el.attrib.get("NAME") or "").strip()
            ),
            None,
        )
        if comp is None:
            return TallyCompanyIdentity(reachable=True)

        name = (comp.findtext("NAME") or comp.attrib.get("NAME") or "").strip() or None
        guid = (comp.findtext("GUID") or "").strip() or None
        version = (
            root.findtext(".//TALLYVERSION") or comp.findtext("VERSION") or ""
        ).strip() or None
        return TallyCompanyIdentity(
            reachable=True,
            company_name=name,
            company_guid=guid,
            tally_version=version,
        )
