"""Automated IMAP (Gmail) email polling and invoice attachment ingestion service."""

from __future__ import annotations

import base64
import contextlib
import email
import email.policy
import email.utils
import hashlib
import hmac
import imaplib
import logging
import os
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import SessionLocal, set_rls_context
from app.core.exceptions import AppError
from app.core.security import ALL_PERMISSIONS, Role, TenantContext
from app.modules.accounting import automation_service
from app.modules.accounting.models import (
    EmailMailboxConfig,
    IngestionChannelConfig,
    IngestionChannelType,
)
from app.modules.accounting.schemas import (
    EmailMailboxConfigResponse,
    EmailMailboxConfigUpsert,
    EmailMailboxSyncResult,
)
from app.modules.audit.service import record_audit_log
from app.modules.documents.engine.llm_provider import HTTPLLMExtractor, LLMExtractor
from app.modules.documents.engine.ocr_engine import OCREngine, get_default_ocr_engine
from app.modules.documents.models import DocumentRecord
from app.modules.organizations.models import Organization
from app.modules.organizations.service import verify_company_in_org
from app.modules.users.models import OrganizationMember

logger = logging.getLogger("finpilot.accounting.email_imap")

_SUPPORTED_ATTACHMENT_MIME: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_ENC_PREFIX = "enc:v1:"
_MAX_EMAILS_PER_SYNC = 25


class IMAPClientProtocol(Protocol):
    """Minimal protocol over stdlib imaplib.IMAP4_SSL for testability."""

    def login(self, user: str, password: str) -> Any: ...
    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> Any: ...
    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]: ...
    def logout(self) -> Any: ...


IMAPFactory = Callable[[str, int], IMAPClientProtocol]


def _default_imap_factory(host: str, port: int) -> IMAPClientProtocol:
    return imaplib.IMAP4_SSL(host=host, port=port, timeout=20)


def _derive_key_bytes(settings: Settings) -> bytes:
    secret = (settings.supabase_jwt_secret or "finpilot-local-imap-secret").encode("utf-8")
    return hashlib.sha256(b"finpilot-imap-v1:" + secret).digest()


def _encrypt_secret(plaintext: str, *, settings: Settings) -> str:
    raw = plaintext.encode("utf-8")
    key = _derive_key_bytes(settings)
    nonce = os.urandom(16)
    stream = bytearray()
    counter = 0
    while len(stream) < len(raw):
        block = hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        stream.extend(block)
        counter += 1
    cipher = bytes(a ^ b for a, b in zip(raw, stream[: len(raw)], strict=True))
    token = base64.urlsafe_b64encode(nonce + cipher).decode("ascii")
    return f"{_ENC_PREFIX}{token}"


def _decrypt_secret(stored: str | None, *, settings: Settings) -> str:
    if not stored:
        return ""
    if not stored.startswith(_ENC_PREFIX):
        return stored
    raw = base64.urlsafe_b64decode(stored.removeprefix(_ENC_PREFIX).encode("ascii"))
    nonce, cipher = raw[:16], raw[16:]
    key = _derive_key_bytes(settings)
    stream = bytearray()
    counter = 0
    while len(stream) < len(cipher):
        block = hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        stream.extend(block)
        counter += 1
    plain = bytes(a ^ b for a, b in zip(cipher, stream[: len(cipher)], strict=True))
    return plain.decode("utf-8")


def _ensure_mailbox_table(db: Session) -> None:
    """Create email_mailbox_configs on first use if Alembic has not been run yet locally."""
    EmailMailboxConfig.__table__.create(bind=db.get_bind(), checkfirst=True)  # type: ignore[attr-defined]


def _serialize_config(cfg: EmailMailboxConfig) -> EmailMailboxConfigResponse:
    return EmailMailboxConfigResponse(
        id=cfg.id,
        organization_id=cfg.organization_id,
        is_enabled=cfg.is_enabled,
        auto_poll_enabled=cfg.auto_poll_enabled,
        imap_host=cfg.imap_host,
        imap_port=cfg.imap_port,
        email_address=cfg.email_address,
        has_app_password=bool(cfg.encrypted_app_password),
        mailbox_folder=cfg.mailbox_folder,
        allowed_senders=list(cfg.allowed_senders or []),
        subject_filter=cfg.subject_filter,
        mark_as_read=cfg.mark_as_read,
        default_company_id=cfg.default_company_id,
        default_tally_connection_id=cfg.default_tally_connection_id,
        last_synced_uid=cfg.last_synced_uid,
        last_synced_at=cfg.last_synced_at,
        last_sync_status=cfg.last_sync_status,
        last_sync_error=cfg.last_sync_error,
        last_sync_count=cfg.last_sync_count,
        created_at=cfg.created_at,
        updated_at=cfg.updated_at,
    )


def get_mailbox_config(
    db: Session,
    *,
    ctx: TenantContext,
) -> EmailMailboxConfigResponse | None:
    _ensure_mailbox_table(db)
    cfg = db.scalar(
        select(EmailMailboxConfig).where(EmailMailboxConfig.organization_id == ctx.organization_id)
    )
    return _serialize_config(cfg) if cfg is not None else None


def upsert_mailbox_config(
    db: Session,
    *,
    ctx: TenantContext,
    payload: EmailMailboxConfigUpsert,
    settings: Settings | None = None,
) -> EmailMailboxConfigResponse:
    resolved_settings = settings or get_settings()
    _ensure_mailbox_table(db)

    clean_email = payload.email_address.strip().lower()
    if "@" not in clean_email:
        raise AppError(
            "Enter a valid Gmail / IMAP email address.",
            code="VALIDATION_ERROR",
            status_code=422,
        )

    clean_host = payload.imap_host.strip().lower()
    clean_folder = payload.mailbox_folder.strip() or "INBOX"
    clean_senders = [s.strip().lower() for s in payload.allowed_senders if s.strip()]
    clean_subject = payload.subject_filter.strip() if payload.subject_filter else None
    validated_company_id = verify_company_in_org(
        db, organization_id=ctx.organization_id, company_id=payload.default_company_id
    )

    cfg = db.scalar(
        select(EmailMailboxConfig).where(EmailMailboxConfig.organization_id == ctx.organization_id)
    )
    cleaned_password = (
        re.sub(r"\s+", "", payload.app_password) if payload.app_password is not None else None
    )
    if cfg is None and not cleaned_password:
        raise AppError(
            "Gmail App Password is required when connecting a mailbox.",
            code="VALIDATION_ERROR",
            status_code=422,
        )

    encrypted_pw = (
        _encrypt_secret(cleaned_password, settings=resolved_settings) if cleaned_password else None
    )

    if cfg is None:
        cfg = EmailMailboxConfig(
            organization_id=ctx.organization_id,
            is_enabled=payload.is_enabled,
            auto_poll_enabled=payload.auto_poll_enabled,
            imap_host=clean_host,
            imap_port=payload.imap_port,
            email_address=clean_email,
            encrypted_app_password=encrypted_pw,
            mailbox_folder=clean_folder,
            allowed_senders=clean_senders,
            subject_filter=clean_subject,
            mark_as_read=payload.mark_as_read,
            default_company_id=validated_company_id,
            default_tally_connection_id=payload.default_tally_connection_id,
            configured_by_user_id=ctx.user_id,
            last_sync_status="idle",
        )
        db.add(cfg)
    else:
        email_changed = cfg.email_address != clean_email or cfg.imap_host != clean_host
        cfg.is_enabled = payload.is_enabled
        cfg.auto_poll_enabled = payload.auto_poll_enabled
        cfg.imap_host = clean_host
        cfg.imap_port = payload.imap_port
        cfg.email_address = clean_email
        if encrypted_pw is not None:
            cfg.encrypted_app_password = encrypted_pw
        cfg.mailbox_folder = clean_folder
        cfg.allowed_senders = clean_senders
        cfg.subject_filter = clean_subject
        cfg.mark_as_read = payload.mark_as_read
        cfg.default_company_id = validated_company_id
        cfg.default_tally_connection_id = payload.default_tally_connection_id
        cfg.configured_by_user_id = ctx.user_id
        if email_changed:
            cfg.last_synced_uid = None
            cfg.last_sync_status = "idle"
            cfg.last_sync_error = None

    # Keep the IngestionChannelConfig row for EMAIL aligned with IMAP mailbox state.
    channel_cfg = db.scalar(
        select(IngestionChannelConfig).where(
            IngestionChannelConfig.organization_id == ctx.organization_id,
            IngestionChannelConfig.channel_type == IngestionChannelType.EMAIL,
        )
    )
    if channel_cfg is None:
        db.add(
            IngestionChannelConfig(
                organization_id=ctx.organization_id,
                channel_type=IngestionChannelType.EMAIL,
                is_enabled=payload.is_enabled,
                inbox_address=clean_email,
                allowed_senders=clean_senders,
                default_company_id=validated_company_id,
                default_tally_connection_id=payload.default_tally_connection_id,
            )
        )
    else:
        channel_cfg.is_enabled = payload.is_enabled
        channel_cfg.inbox_address = clean_email
        channel_cfg.allowed_senders = clean_senders
        channel_cfg.default_company_id = validated_company_id
        channel_cfg.default_tally_connection_id = payload.default_tally_connection_id

    record_audit_log(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="email_mailbox.configured",
        resource_type="email_mailbox",
        resource_id=clean_email,
        after_state={
            "is_enabled": cfg.is_enabled,
            "auto_poll_enabled": cfg.auto_poll_enabled,
            "imap_host": cfg.imap_host,
            "email_address": clean_email,
            "allowed_senders": clean_senders,
        },
    )
    db.commit()
    db.refresh(cfg)
    return _serialize_config(cfg)


def _sender_matches_allowlist(sender_email: str, allowed_senders: list[str]) -> bool:
    if not allowed_senders:
        return True
    sender_low = sender_email.strip().lower()
    if not sender_low:
        return False
    domain = sender_low.split("@", 1)[1] if "@" in sender_low else ""
    for rule in allowed_senders:
        pat = rule.strip().lower()
        if not pat:
            continue
        if sender_low == pat:
            return True
        if pat.startswith("@") and sender_low.endswith(pat):
            return True
        if domain and pat == domain:
            return True
    return False


def _extract_supported_attachments(msg: EmailMessage) -> list[tuple[str, str, bytes]]:
    found: list[tuple[str, str, bytes]] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        disp = str(part.get_content_disposition() or "").lower()
        filename = part.get_filename() or ""
        ctype = (part.get_content_type() or "").lower()
        ext = os.path.splitext(filename.lower())[1]
        if (
            not filename
            and disp != "attachment"
            and ctype not in _SUPPORTED_ATTACHMENT_MIME.values()
        ):
            continue
        if ext in _SUPPORTED_ATTACHMENT_MIME:
            resolved_ctype = _SUPPORTED_ATTACHMENT_MIME[ext]
        elif ctype in _SUPPORTED_ATTACHMENT_MIME.values():
            ext_for_ctype = {
                "application/pdf": ".pdf",
                "image/png": ".png",
                "image/jpeg": ".jpg",
                "image/jpg": ".jpg",
                "image/webp": ".webp",
            }[ctype]
            resolved_ctype = "image/jpeg" if ctype == "image/jpg" else ctype
            filename = filename or f"email_attachment{ext_for_ctype}"
        else:
            continue
        payload = part.get_payload(decode=True)
        if isinstance(payload, (bytes, bytearray)) and len(payload) > 0:
            found.append((filename, resolved_ctype, bytes(payload)))
    return found


def _parse_uid_search_tokens(raw_items: list[Any]) -> list[int]:
    uids: list[int] = []
    for chunk in raw_items:
        if not chunk:
            continue
        text_chunk = (
            chunk.decode("utf-8", errors="ignore") if isinstance(chunk, bytes) else str(chunk)
        )
        for tok in text_chunk.split():
            if tok.isdigit():
                uids.append(int(tok))
    return sorted(set(uids))


def _resolve_actor_user_id(db: Session, *, cfg: EmailMailboxConfig) -> uuid.UUID:
    if cfg.configured_by_user_id is not None:
        return cfg.configured_by_user_id
    member = db.scalar(
        select(OrganizationMember)
        .where(
            OrganizationMember.organization_id == cfg.organization_id,
            OrganizationMember.is_active.is_(True),
        )
        .order_by(OrganizationMember.created_at.asc())
    )
    if member is None:
        raise AppError(
            "Organization has no active member to attribute automated email ingestion.",
            code="EMAIL_SYNC_ACTOR_MISSING",
            status_code=422,
        )
    return member.user_id


def sync_mailbox_for_org(
    db: Session,
    *,
    organization_id: uuid.UUID,
    actor_user_id: uuid.UUID | None = None,
    settings: Settings | None = None,
    imap_factory: IMAPFactory | None = None,
    ocr_engine: OCREngine | None = None,
    llm_extractor: LLMExtractor | None = None,
    lookback_days: int = 7,
) -> EmailMailboxSyncResult:
    """Connect to the configured IMAP inbox, fetch unseen/new invoice emails, and process them."""
    resolved_settings = settings or get_settings()
    _ensure_mailbox_table(db)

    cfg = db.scalar(
        select(EmailMailboxConfig).where(EmailMailboxConfig.organization_id == organization_id)
    )
    if cfg is None:
        raise AppError(
            "No Gmail / IMAP mailbox is configured for this organization.",
            code="EMAIL_MAILBOX_NOT_CONFIGURED",
            status_code=404,
        )
    if not cfg.is_enabled:
        raise AppError(
            "Gmail / Email ingestion is disabled for this organization.",
            code="EMAIL_MAILBOX_DISABLED",
            status_code=422,
        )
    app_password = _decrypt_secret(cfg.encrypted_app_password, settings=resolved_settings)
    if not app_password:
        raise AppError(
            "Gmail App Password is missing; save your App Password first.",
            code="VALIDATION_ERROR",
            status_code=422,
        )

    effective_actor_id = actor_user_id or _resolve_actor_user_id(db, cfg=cfg)
    ctx = TenantContext(
        user_id=effective_actor_id,
        supabase_user_id=str(effective_actor_id),
        email=cfg.email_address,
        organization_id=organization_id,
        role=Role.ADMINISTRATOR,
        permissions=frozenset(ALL_PERMISSIONS),
    )

    resolved_llm: LLMExtractor | None = llm_extractor
    if resolved_llm is None and resolved_settings.llm_provider != "deterministic":
        resolved_llm = HTTPLLMExtractor(settings=resolved_settings)
    resolved_ocr = ocr_engine or get_default_ocr_engine()

    factory = imap_factory or _default_imap_factory
    emails_checked = 0
    attachments_processed = 0
    duplicates_skipped = 0
    skipped_reasons: list[str] = []
    errors: list[str] = []
    created_tx_ids: list[uuid.UUID] = []
    highest_uid = cfg.last_synced_uid or 0

    client: IMAPClientProtocol | None = None
    try:
        client = factory(cfg.imap_host, cfg.imap_port)
        client.login(cfg.email_address, app_password)
        status_sel, _ = client.select(cfg.mailbox_folder, readonly=not cfg.mark_as_read)
        if status_sel != "OK":
            raise AppError(
                f"Failed to select IMAP folder '{cfg.mailbox_folder}'.",
                code="EMAIL_IMAP_FOLDER_ERROR",
                status_code=502,
            )

        if cfg.last_synced_uid is not None:
            criteria = f"UID {cfg.last_synced_uid + 1}:*"
            status_srch, srch_data = client.uid("SEARCH", criteria)
        else:
            since_str = (datetime.now(UTC) - timedelta(days=lookback_days)).strftime("%d-%b-%Y")
            status_srch, srch_data = client.uid("SEARCH", "SINCE", since_str)

        if status_srch != "OK":
            raise AppError(
                "IMAP UID SEARCH failed while scanning inbox.",
                code="EMAIL_IMAP_SEARCH_FAILED",
                status_code=502,
            )

        candidate_uids = [
            uid
            for uid in _parse_uid_search_tokens(srch_data)
            if cfg.last_synced_uid is None or uid > cfg.last_synced_uid
        ]
        # Bound per-sync batch size to keep response times and API usage predictable.
        candidate_uids = candidate_uids[-_MAX_EMAILS_PER_SYNC:]

        for uid in candidate_uids:
            emails_checked += 1
            highest_uid = max(highest_uid, uid)
            try:
                status_f, fetch_data = client.uid("FETCH", str(uid), "(RFC822)")
                if status_f != "OK" or not fetch_data:
                    errors.append(f"UID {uid}: failed to fetch message body.")
                    continue
                raw_bytes: bytes | None = None
                for item in fetch_data:
                    if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
                        raw_bytes = item[1]
                        break
                if raw_bytes is None:
                    continue

                parsed_msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
                assert isinstance(parsed_msg, EmailMessage)
                _, sender_addr = email.utils.parseaddr(str(parsed_msg.get("From") or ""))
                sender_low = sender_addr.strip().lower()
                subject_str = str(parsed_msg.get("Subject") or "").strip()

                if not _sender_matches_allowlist(sender_low, list(cfg.allowed_senders or [])):
                    skipped_reasons.append(f"UID {uid} ({sender_low}): sender not in allowlist")
                    continue
                if cfg.subject_filter and cfg.subject_filter.lower() not in subject_str.lower():
                    skipped_reasons.append(f"UID {uid}: subject did not match filter")
                    continue

                attachments = _extract_supported_attachments(parsed_msg)
                if not attachments:
                    skipped_reasons.append(f"UID {uid}: no PDF/image attachment found")
                    continue

                for fname, ctype, fbytes in attachments:
                    file_sha = hashlib.sha256(fbytes).hexdigest()
                    already = db.scalar(
                        select(DocumentRecord.id).where(
                            DocumentRecord.organization_id == organization_id,
                            DocumentRecord.file_sha256 == file_sha,
                        )
                    )
                    if already is not None:
                        duplicates_skipped += 1
                        continue
                    try:
                        tx = automation_service.process_trade_document(
                            db,
                            ctx=ctx,
                            filename=fname,
                            content_type=ctype,
                            file_bytes=fbytes,
                            channel=IngestionChannelType.EMAIL,
                            tally_connection_id=cfg.default_tally_connection_id,
                            company_id=cfg.default_company_id,
                            ocr_engine=resolved_ocr,
                            llm_extractor=resolved_llm,
                            settings=resolved_settings,
                        )
                        attachments_processed += 1
                        created_tx_ids.append(tx.id)
                    except AppError as exc:
                        errors.append(f"UID {uid} ({fname}): {exc.message}")

                if cfg.mark_as_read:
                    client.uid("STORE", str(uid), "+FLAGS.SILENT", "(\\Seen)")
            except Exception as exc:  # noqa: BLE001
                logger.warning("Email UID %s processing error: %s", uid, exc)
                errors.append(f"UID {uid}: {exc}")

        if highest_uid > (cfg.last_synced_uid or 0):
            cfg.last_synced_uid = highest_uid
        cfg.last_synced_at = datetime.now(UTC)
        cfg.last_sync_status = "error" if errors and attachments_processed == 0 else "ok"
        cfg.last_sync_error = "; ".join(errors[:5]) if errors else None
        cfg.last_sync_count = attachments_processed

        record_audit_log(
            db,
            organization_id=organization_id,
            actor_user_id=effective_actor_id,
            action="email_mailbox.synced",
            resource_type="email_mailbox",
            resource_id=cfg.email_address,
            after_state={
                "emails_checked": emails_checked,
                "attachments_processed": attachments_processed,
                "duplicates_skipped": duplicates_skipped,
                "last_synced_uid": cfg.last_synced_uid,
            },
        )
        db.commit()
    except imaplib.IMAP4.error as exc:
        cfg.last_synced_at = datetime.now(UTC)
        cfg.last_sync_status = "error"
        cfg.last_sync_error = f"IMAP login/connection error: {exc}"
        db.commit()
        raise AppError(
            message=f"Gmail/IMAP connection failed: {exc}",
            code="EMAIL_IMAP_AUTH_FAILED",
            status_code=502,
        ) from exc
    except OSError as exc:
        cfg.last_synced_at = datetime.now(UTC)
        cfg.last_sync_status = "error"
        cfg.last_sync_error = f"Network error: {exc}"
        db.commit()
        raise AppError(
            message=f"Could not reach IMAP server '{cfg.imap_host}:{cfg.imap_port}': {exc}",
            code="EMAIL_IMAP_NETWORK_ERROR",
            status_code=502,
        ) from exc
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                client.logout()

    return EmailMailboxSyncResult(
        emails_checked=emails_checked,
        attachments_processed=attachments_processed,
        duplicates_skipped=duplicates_skipped,
        skipped_reasons=skipped_reasons[:20],
        errors=errors[:20],
        last_synced_uid=cfg.last_synced_uid,
        created_transaction_ids=created_tx_ids,
    )


def poll_all_enabled_mailboxes(
    settings: Settings | None = None,
    *,
    imap_factory: IMAPFactory | None = None,
) -> int:
    """Poll every organization's auto-poll enabled IMAP mailbox cleanly inside RLS context."""
    resolved_settings = settings or get_settings()
    total_ingested = 0
    with SessionLocal() as db:
        _ensure_mailbox_table(db)
        org_ids = list(db.scalars(select(Organization.id)).all())

    for org_id in org_ids:
        try:
            with SessionLocal() as db:
                set_rls_context(db, organization_id=org_id)
                cfg = db.scalar(
                    select(EmailMailboxConfig).where(
                        EmailMailboxConfig.organization_id == org_id,
                        EmailMailboxConfig.is_enabled.is_(True),
                        EmailMailboxConfig.auto_poll_enabled.is_(True),
                    )
                )
                if cfg is None or not cfg.encrypted_app_password:
                    continue
                res = sync_mailbox_for_org(
                    db,
                    organization_id=org_id,
                    settings=resolved_settings,
                    imap_factory=imap_factory,
                )
                total_ingested += res.attachments_processed
        except Exception as exc:  # noqa: BLE001
            logger.warning("Background email poll failed for org %s: %s", org_id, exc)
    return total_ingested
