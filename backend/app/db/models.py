from __future__ import annotations

import enum
import uuid
from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum as SAEnum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def _enum_values(enum_cls: type[enum.Enum]) -> list[str]:
    return [member.value for member in enum_cls]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MatchTier(str, enum.Enum):
    STRONG = "Strong"
    MODERATE = "Moderate"
    WEAK = "Weak"
    INELIGIBLE = "Ineligible"


class ApplicationStatus(str, enum.Enum):
    DISCOVERED = "Discovered"
    ANALYZED = "Analyzed"
    SHORTLISTED = "Shortlisted"
    PENDING_APPROVAL = "Pending Approval"
    APPLIED = "Applied"
    APPLICATION_FAILED = "Application Failed"
    HR_CONTACTED = "HR Contacted"
    INTERVIEW = "Interview"
    REJECTED = "Rejected"
    SELECTED = "Selected"
    WITHDRAWN = "Withdrawn"


class EmailStatus(str, enum.Enum):
    DRAFT = "Draft"
    APPROVED = "Approved"
    SENT = "Sent"
    REPLIED = "Replied"
    BOUNCED = "Bounced"


class MasterProfile(Base):
    __tablename__ = "master_profiles"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    version_tag: Mapped[str] = mapped_column(String(50), nullable=False)
    raw_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    parsed_json: Mapped[dict] = mapped_column(
        JSON, nullable=False, default=dict, server_default=text("'{}'")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    match_analyses: Mapped[list["MatchAnalysis"]] = relationship(
        back_populates="profile", cascade="all, delete-orphan"
    )


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    source: Mapped[str] = mapped_column(String(100), nullable=False)
    external_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    job_title: Mapped[str] = mapped_column(String(255), nullable=False)
    job_url: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    apply_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    location_raw: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    is_remote: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    salary_min: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    salary_max: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    salary_currency: Mapped[Optional[str]] = mapped_column(String(3), nullable=True)
    experience_min_years: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    description_raw: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    description_clean: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    applicant_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    applicant_count_is_estimate: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    posted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    match_analyses: Mapped[list["MatchAnalysis"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )
    application: Mapped[Optional["Application"]] = relationship(
        back_populates="job", uselist=False, cascade="all, delete-orphan"
    )


class MatchAnalysis(Base):
    __tablename__ = "match_analyses"
    __table_args__ = (
        CheckConstraint(
            "match_score >= 0 AND match_score <= 100", name="match_score_range"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
    )
    profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("master_profiles.id", ondelete="CASCADE"), nullable=False
    )
    match_score: Mapped[int] = mapped_column(Integer, nullable=False)
    match_tier: Mapped[MatchTier] = mapped_column(
        SAEnum(
            MatchTier,
            name="match_tier",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=_enum_values,
            length=50,
        ),
        nullable=False,
    )
    is_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    ineligibility_reasons: Mapped[list] = mapped_column(
        JSON, nullable=False, default=list, server_default=text("'[]'")
    )
    matched_skills: Mapped[list] = mapped_column(
        JSON, nullable=False, default=list, server_default=text("'[]'")
    )
    missing_skills: Mapped[list] = mapped_column(
        JSON, nullable=False, default=list, server_default=text("'[]'")
    )
    score_explanation: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    analyzed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    job: Mapped["Job"] = relationship(back_populates="match_analyses")
    profile: Mapped["MasterProfile"] = relationship(back_populates="match_analyses")


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    analysis_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("match_analyses.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[ApplicationStatus] = mapped_column(
        SAEnum(
            ApplicationStatus,
            name="application_status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=_enum_values,
            length=50,
        ),
        nullable=False,
    )
    resume_version_path: Mapped[Optional[str]] = mapped_column(
        String(500), nullable=True
    )
    cover_letter_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    application_method: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    confirmation_reference: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    applied_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    follow_up_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    job: Mapped["Job"] = relationship(back_populates="application")
    analysis: Mapped["MatchAnalysis"] = relationship()
    outreach_emails: Mapped[list["OutreachEmail"]] = relationship(
        back_populates="application", cascade="all, delete-orphan"
    )


class OutreachEmail(Base):
    __tablename__ = "outreach_emails"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    hr_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    hr_role: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    hr_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    source_verification: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    gmail_draft_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    gmail_message_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    subject: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    body_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    email_status: Mapped[EmailStatus] = mapped_column(
        SAEnum(
            EmailStatus,
            name="email_status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=_enum_values,
            length=50,
        ),
        nullable=False,
    )
    sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    application: Mapped["Application"] = relationship(back_populates="outreach_emails")
