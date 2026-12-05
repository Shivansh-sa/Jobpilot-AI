import csv
import html
import io
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timezone, tzinfo
from typing import Optional
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import (
    Application,
    EmailStatus,
    Job,
    OutreachEmail,
)
from app.services.application_dispatch import send_email_message

logger = logging.getLogger(__name__)
_SHEET_COLUMNS = (
    "date",
    "company",
    "role",
    "hr_email",
    "apply_link",
    "channel",
    "status",
)


@dataclass(frozen=True)
class AppliedApplicationRow:
    application: Application
    job: Job
    applied_at_local: datetime
    hr_email: Optional[str]


def _local_timezone() -> tzinfo:
    try:
        return ZoneInfo(settings.APPLIED_LOG_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return timezone.utc


def _to_local(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_local_timezone())


def local_day_bounds_utc(target_date: date) -> tuple[datetime, datetime]:
    local_start = datetime.combine(target_date, time.min, tzinfo=_local_timezone())
    local_end = datetime.combine(target_date, time.max, tzinfo=_local_timezone())
    return (
        local_start.astimezone(timezone.utc),
        local_end.astimezone(timezone.utc),
    )


async def get_application_hr_emails(
    session: AsyncSession,
    application_ids: list,
    *,
    sent_only: bool = True,
) -> dict:
    if not application_ids:
        return {}
    statement = select(OutreachEmail).where(
        OutreachEmail.application_id.in_(application_ids),
        OutreachEmail.hr_email.is_not(None),
    )
    if sent_only:
        statement = statement.where(
            OutreachEmail.email_status == EmailStatus.SENT,
            OutreachEmail.sent_at.is_not(None),
        )
    rows = (
        await session.scalars(
            statement.order_by(
                OutreachEmail.sent_at.desc(),
                OutreachEmail.created_at.desc(),
            )
        )
    ).all()
    emails: dict = {}
    for row in rows:
        emails.setdefault(row.application_id, row.hr_email)
    return emails


async def _load_tracking_rows(
    session: AsyncSession,
    target_date: date | None,
) -> list[AppliedApplicationRow]:
    rows = (
        await session.execute(
            select(Application, Job)
            .join(Job, Application.job_id == Job.id)
            .where(
                Application.applied_at.is_not(None),
            )
            .order_by(Application.applied_at.desc())
        )
    ).all()
    matching = [
        (application, job, _to_local(application.applied_at))
        for application, job in rows
        if application.applied_at is not None
        and (
            target_date is None
            or _to_local(application.applied_at).date() == target_date
        )
    ]
    hr_emails = await get_application_hr_emails(
        session,
        [application.id for application, _, _ in matching],
        sent_only=True,
    )
    return [
        AppliedApplicationRow(
            application=application,
            job=job,
            applied_at_local=applied_at_local,
            hr_email=hr_emails.get(application.id),
        )
        for application, job, applied_at_local in matching
    ]


async def load_applied_rows(
    session: AsyncSession,
    target_date: date | None = None,
) -> tuple[date, list[AppliedApplicationRow]]:
    report_date = target_date or _to_local(datetime.now(timezone.utc)).date()
    return report_date, await _load_tracking_rows(session, report_date)


async def load_all_tracking_rows(
    session: AsyncSession,
) -> list[AppliedApplicationRow]:
    return await _load_tracking_rows(session, None)


def application_sheet_entry(
    application: Application,
    job: Job,
    hr_email: Optional[str] = None,
) -> dict[str, str]:
    applied_at = application.applied_at or datetime.now(timezone.utc)
    return {
        "date": _to_local(applied_at).date().isoformat(),
        "company": job.company_name,
        "role": job.job_title,
        "hr_email": hr_email or "",
        "apply_link": job.apply_url or "",
        "channel": application.application_method or "portal",
        "status": application.status.value,
    }


async def push_application_to_google_sheet(entry: dict) -> None:
    webhook_url = settings.GOOGLE_SHEET_WEBHOOK_URL
    if not webhook_url:
        return
    payload = {column: entry.get(column, "") for column in _SHEET_COLUMNS}
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(webhook_url, json=payload)
            response.raise_for_status()
    except Exception as exc:
        logger.warning(
            "Google Sheets webhook sync failed (%s)",
            type(exc).__name__,
        )


def _safe_apply_link(value: Optional[str]) -> str:
    if not value:
        return ""
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    return value


def _report_bodies(
    report_date: date,
    rows: list[AppliedApplicationRow],
) -> tuple[str, str]:
    timezone_name = getattr(_local_timezone(), "key", "UTC")
    columns = (
        "Company",
        "Role",
        "HR Email Sent To",
        "Direct Apply Link",
        "Channel",
        "Time",
    )
    text_rows: list[list[str]] = []
    html_rows: list[str] = []
    for row in rows:
        apply_link = _safe_apply_link(row.job.apply_url)
        values = [
            row.job.company_name,
            row.job.job_title,
            row.hr_email or "",
            apply_link,
            row.application.application_method or "portal",
            row.applied_at_local.strftime("%I:%M %p"),
        ]
        text_rows.append(values)
        link_markup = (
            f'<a href="{html.escape(apply_link, quote=True)}">'
            f"{html.escape(apply_link)}</a>"
            if apply_link
            else ""
        )
        html_values = [
            html.escape(row.job.company_name),
            html.escape(row.job.job_title),
            html.escape(row.hr_email or ""),
            link_markup,
            html.escape(row.application.application_method or "portal"),
            html.escape(row.applied_at_local.strftime("%I:%M %p")),
        ]
        html_rows.append(
            "<tr>" + "".join(f"<td>{value}</td>" for value in html_values) + "</tr>"
        )

    text_lines = [
        f"Applied Jobs Summary — {report_date.isoformat()} ({timezone_name})",
        "",
        " | ".join(columns),
        *(" | ".join(values) for values in text_rows),
        "",
        f"Total: {len(rows)}",
    ]
    table_rows = "".join(html_rows) or (
        f'<tr><td colspan="{len(columns)}">No applied jobs recorded.</td></tr>'
    )
    html_body = (
        "<!doctype html><html><body>"
        f"<h2>Applied Jobs Summary — {report_date.isoformat()}</h2>"
        "<table border=\"1\" cellpadding=\"6\" cellspacing=\"0\">"
        "<thead><tr>"
        + "".join(f"<th>{html.escape(column)}</th>" for column in columns)
        + "</tr></thead><tbody>"
        + table_rows
        + "</tbody></table>"
        f"<p>Total: {len(rows)}</p>"
        "</body></html>"
    )
    return "\n".join(text_lines), html_body


async def send_daily_summary_email(
    session: AsyncSession,
    target_date: date | None = None,
    recipient: str | None = None,
) -> dict[str, str | int]:
    report_date, rows = await load_applied_rows(session, target_date)
    target = recipient or settings.REPORT_RECIPIENT_EMAIL
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", target):
        raise ValueError("A valid report recipient email is required")
    body_text, body_html = _report_bodies(report_date, rows)
    await send_email_message(
        target,
        f"JobPilot AI — Applied Jobs Summary for {report_date.isoformat()}",
        body_text,
        body_html=body_html,
    )
    return {
        "recipient": target,
        "date": report_date.isoformat(),
        "count": len(rows),
    }


def applied_rows_csv(
    rows: list[AppliedApplicationRow],
) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        ("Date", "Company", "Role", "HR Email", "Apply Link", "Channel", "Status")
    )

    def safe_cell(value: str) -> str:
        cleaned = str(value).replace("\r", " ").replace("\n", " ").strip()
        if cleaned.startswith(("=", "+", "-", "@")):
            return f"'{cleaned}"
        return cleaned

    for row in rows:
        entry = application_sheet_entry(
            row.application, row.job, row.hr_email
        )
        writer.writerow(safe_cell(entry[column]) for column in _SHEET_COLUMNS)
    return "\ufeff" + output.getvalue()
