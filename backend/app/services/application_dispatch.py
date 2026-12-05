import asyncio
import base64
import logging
import re
import smtplib
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import (
    Application,
    ApplicationStatus,
    Job,
    OutreachEmail,
)
from app.schemas.profile import Profile
from app.services.ai.doc_generator import generate_tailored_document
from app.services.documents.pdf_builder import (
    build_resume_pdf,
    resolve_resume_pdf_path,
)

logger = logging.getLogger(__name__)

_EMAIL_PATTERN = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.IGNORECASE)


class ApplicationDispatchError(RuntimeError):
    pass


@dataclass
class DispatchResult:
    channel: str
    delivery_method: str
    recipient: Optional[str]
    confirmation_reference: Optional[str]
    applied_at: datetime
    dry_run: bool
    error: Optional[str] = None


def extract_email(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    match = _EMAIL_PATTERN.search(value)
    return match.group(0) if match else None


def _mailto_address(value: Optional[str]) -> Optional[str]:
    if not value or not value.lower().startswith("mailto:"):
        return None
    return extract_email(value)


async def resolve_recipient_email(
    session: AsyncSession,
    application: Application,
    job: Job,
    requested_email: Optional[str] = None,
) -> Optional[str]:
    if requested_email:
        return extract_email(requested_email)

    outreach_email = await session.scalar(
        select(OutreachEmail)
        .where(
            OutreachEmail.application_id == application.id,
            OutreachEmail.hr_email.is_not(None),
        )
        .order_by(OutreachEmail.created_at.desc())
        .limit(1)
    )
    if outreach_email is not None:
        resolved = extract_email(outreach_email.hr_email)
        if resolved:
            return resolved

    for value in (job.apply_url, job.job_url):
        resolved = _mailto_address(value)
        if resolved:
            return resolved

    for text in (job.description_clean, job.description_raw):
        resolved = extract_email(text)
        if resolved:
            return resolved

    return extract_email(settings.APPLICATION_EMAIL_TO)


def _resume_path(application: Application) -> Optional[Path]:
    return resolve_resume_pdf_path(application.resume_version_path)


async def ensure_application_documents(
    application: Application,
    job: Job,
    candidate: Optional[Profile],
) -> None:
    if _resume_path(application) is not None:
        return
    tailored = await generate_tailored_document(candidate, job)
    resume_path = await asyncio.to_thread(
        build_resume_pdf,
        tailored,
        candidate,
        str(application.id),
    )
    application.resume_version_path = resume_path
    application.cover_letter_text = tailored.cover_letter_text
    if _resume_path(application) is None:
        raise FileNotFoundError("Generated resume PDF could not be found")


def _subject(application: Application, job: Job) -> str:
    return f"Application for {job.job_title} at {job.company_name}"


def _body(application: Application, job: Job, candidate: Profile) -> str:
    if application.cover_letter_text and application.cover_letter_text.strip():
        return application.cover_letter_text.strip()
    name = candidate.basics.name or "Candidate"
    return (
        f"Dear Hiring Team,\n\n"
        f"I am applying for the {job.job_title} role at {job.company_name}. "
        f"My tailored resume is attached for your review.\n\n"
        f"Best regards,\n{name}"
    )


async def _send_via_resend(
    recipient: str,
    subject: str,
    body: str,
    candidate: Optional[Profile],
    attachment: Optional[bytes],
    filename: str,
    html_body: Optional[str] = None,
    reply_to: Optional[str] = None,
) -> Optional[str]:
    if not settings.RESEND_API_KEY or not settings.APPLICATION_FROM_EMAIL:
        return None

    payload: dict = {
        "from": settings.APPLICATION_FROM_EMAIL,
        "to": [recipient],
        "subject": subject,
        "text": body,
    }
    reply_to_address = reply_to or (
        candidate.basics.email if candidate else None
    )
    if reply_to_address:
        payload["reply_to"] = reply_to_address
    if html_body:
        payload["html"] = html_body
    if attachment:
        payload["attachments"] = [
            {
                "filename": filename,
                "content": base64.b64encode(attachment).decode("ascii"),
            }
        ]

    async with httpx.AsyncClient(timeout=settings.DISCOVERY_HTTP_TIMEOUT_SECONDS) as client:
        response = await client.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}"},
            json=payload,
        )
        response.raise_for_status()
        data = response.json()
    return str(data.get("id") or f"resend-{uuid.uuid4().hex[:12]}")


def _smtp_send(
    recipient: str,
    subject: str,
    body: str,
    candidate: Optional[Profile],
    attachment: Optional[bytes],
    filename: str,
    html_body: Optional[str] = None,
    reply_to: Optional[str] = None,
) -> None:
    message = EmailMessage()
    message["From"] = settings.APPLICATION_FROM_EMAIL
    message["To"] = recipient
    message["Subject"] = subject
    reply_to_address = reply_to or (
        candidate.basics.email if candidate else None
    )
    if reply_to_address:
        message["Reply-To"] = reply_to_address
    message.set_content(body)
    if html_body:
        message.add_alternative(html_body, subtype="html")
    if attachment:
        message.add_attachment(
            attachment,
            maintype="application",
            subtype="pdf",
            filename=filename,
        )

    if settings.SMTP_USE_TLS:
        server: smtplib.SMTP = smtplib.SMTP(
            settings.SMTP_HOST,
            settings.SMTP_PORT,
            timeout=settings.SMTP_TIMEOUT_SECONDS,
        )
    else:
        server = smtplib.SMTP_SSL(
            settings.SMTP_HOST,
            settings.SMTP_PORT,
            timeout=settings.SMTP_TIMEOUT_SECONDS,
        )
    try:
        if settings.SMTP_USE_TLS:
            server.starttls()
        if settings.SMTP_USERNAME:
            server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
        server.send_message(message)
    finally:
        server.quit()


async def send_email_message(
    recipient: str,
    subject: str,
    body_text: str,
    *,
    body_html: Optional[str] = None,
    reply_to: Optional[str] = None,
    attachment: Optional[bytes] = None,
    filename: str = "resume.pdf",
) -> str:
    errors: list[Exception] = []
    if settings.RESEND_API_KEY and settings.APPLICATION_FROM_EMAIL:
        try:
            reference = await _send_via_resend(
                recipient,
                subject,
                body_text,
                None,
                attachment,
                filename,
                body_html,
                reply_to,
            )
            if reference:
                return reference
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            errors.append(exc)
            logger.exception("Resend email delivery failed")

    if settings.SMTP_HOST and settings.APPLICATION_FROM_EMAIL:
        try:
            await asyncio.to_thread(
                _smtp_send,
                recipient,
                subject,
                body_text,
                None,
                attachment,
                filename,
                body_html,
                reply_to,
            )
            return f"smtp-{uuid.uuid4().hex[:12]}"
        except (OSError, smtplib.SMTPException) as exc:
            errors.append(exc)
            logger.exception("SMTP email delivery failed")

    if errors:
        raise ApplicationDispatchError(
            "Configured email providers could not deliver the message"
        ) from errors[-1]
    raise ApplicationDispatchError("No email delivery provider is configured")


async def send_application_email(
    session: AsyncSession,
    application: Application,
    job: Job,
    candidate: Profile,
    requested_email: Optional[str] = None,
) -> DispatchResult:
    now = datetime.now(timezone.utc)
    recipient = await resolve_recipient_email(
        session, application, job, requested_email
    )
    if not recipient:
        return DispatchResult(
            channel="Portal",
            delivery_method="portal",
            recipient=None,
            confirmation_reference=None,
            applied_at=now,
            dry_run=False,
        )

    await ensure_application_documents(application, job, candidate)
    subject = _subject(application, job)
    body = _body(application, job, candidate)
    resume_path = _resume_path(application)
    if resume_path is None:
        raise FileNotFoundError("Generated resume PDF could not be found")
    attachment = resume_path.read_bytes()
    filename = resume_path.name

    error: Optional[str] = None
    if settings.RESEND_API_KEY and settings.APPLICATION_FROM_EMAIL:
        try:
            reference = await _send_via_resend(
                recipient, subject, body, candidate, attachment, filename
            )
            if reference:
                return DispatchResult(
                    channel="Auto Email",
                    delivery_method="resend",
                    recipient=recipient,
                    confirmation_reference=reference,
                    applied_at=now,
                    dry_run=False,
                )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            error = f"Resend delivery failed: {exc}"
            logger.exception("Resend application delivery failed")

    if settings.SMTP_HOST and settings.APPLICATION_FROM_EMAIL:
        try:
            await asyncio.to_thread(
                _smtp_send,
                recipient,
                subject,
                body,
                candidate,
                attachment,
                filename,
            )
            return DispatchResult(
                channel="Auto Email",
                delivery_method="smtp",
                recipient=recipient,
                confirmation_reference=f"smtp-{uuid.uuid4().hex[:12]}",
                applied_at=now,
                dry_run=False,
            )
        except (OSError, smtplib.SMTPException) as exc:
            error = f"SMTP delivery failed: {exc}"
            logger.exception("SMTP application delivery failed")

    if error:
        raise ApplicationDispatchError(error)

    logger.info(
        "Dry-run application dispatch: to=%s subject=%s attachment=%s",
        recipient,
        subject,
        bool(attachment),
    )
    return DispatchResult(
        channel="Auto Email",
        delivery_method="dry_run",
        recipient=recipient,
        confirmation_reference=f"dry-run-{uuid.uuid4().hex[:12]}",
        applied_at=now,
        dry_run=True,
        error=error,
    )


async def auto_approve_application(
    session: AsyncSession,
    application: Application,
    job: Job,
    candidate: Profile,
) -> Optional[DispatchResult]:
    if application.status is not ApplicationStatus.SHORTLISTED:
        return None

    await ensure_application_documents(application, job, candidate)
    application.status = ApplicationStatus.PENDING_APPROVAL
    result = await send_application_email(session, application, job, candidate)

    if result.recipient:
        application.status = ApplicationStatus.APPLIED
        application.application_method = "auto_email"
        application.applied_at = result.applied_at
        application.confirmation_reference = result.confirmation_reference
    else:
        application.application_method = "portal"

    await session.commit()
    return result
