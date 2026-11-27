"""initial schema

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-11-27 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

match_tier_enum = sa.Enum(
    "Strong",
    "Moderate",
    "Weak",
    "Ineligible",
    name="match_tier",
    native_enum=False,
    create_constraint=True,
    length=50,
)
application_status_enum = sa.Enum(
    "Discovered",
    "Analyzed",
    "Shortlisted",
    "Pending Approval",
    "Applied",
    "Application Failed",
    "HR Contacted",
    "Interview",
    "Rejected",
    "Selected",
    "Withdrawn",
    name="application_status",
    native_enum=False,
    create_constraint=True,
    length=50,
)
email_status_enum = sa.Enum(
    "Draft",
    "Approved",
    "Sent",
    "Replied",
    "Bounced",
    name="email_status",
    native_enum=False,
    create_constraint=True,
    length=50,
)


def upgrade() -> None:
    op.create_table(
        "master_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("version_tag", sa.String(length=50), nullable=False),
        sa.Column("raw_markdown", sa.Text(), nullable=False),
        sa.Column(
            "parsed_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_master_profiles"),
    )

    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=100), nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=True),
        sa.Column("company_name", sa.String(length=255), nullable=False),
        sa.Column("job_title", sa.String(length=255), nullable=False),
        sa.Column("job_url", sa.Text(), nullable=False),
        sa.Column("apply_url", sa.Text(), nullable=True),
        sa.Column("location_raw", sa.String(length=500), nullable=True),
        sa.Column(
            "is_remote",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("salary_min", sa.Integer(), nullable=True),
        sa.Column("salary_max", sa.Integer(), nullable=True),
        sa.Column("salary_currency", sa.String(length=3), nullable=True),
        sa.Column("experience_min_years", sa.Float(), nullable=True),
        sa.Column("description_raw", sa.Text(), nullable=True),
        sa.Column("description_clean", sa.Text(), nullable=True),
        sa.Column("applicant_count", sa.Integer(), nullable=True),
        sa.Column(
            "applicant_count_is_estimate",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "discovered_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_jobs"),
        sa.UniqueConstraint("fingerprint", name="uq_jobs_fingerprint"),
        sa.UniqueConstraint("job_url", name="uq_jobs_job_url"),
    )

    op.create_table(
        "match_analyses",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("match_score", sa.Integer(), nullable=False),
        sa.Column("match_tier", match_tier_enum, nullable=False),
        sa.Column("is_eligible", sa.Boolean(), nullable=False),
        sa.Column(
            "ineligibility_reasons",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "matched_skills",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "missing_skills",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column("score_explanation", sa.Text(), nullable=True),
        sa.Column(
            "analyzed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "match_score >= 0 AND match_score <= 100",
            name="ck_match_analyses_match_score_range",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_match_analyses_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["master_profiles.id"],
            name="fk_match_analyses_profile_id_master_profiles",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_match_analyses"),
    )

    op.create_table(
        "applications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("status", application_status_enum, nullable=False),
        sa.Column("resume_version_path", sa.String(length=500), nullable=True),
        sa.Column("cover_letter_text", sa.Text(), nullable=True),
        sa.Column("application_method", sa.String(length=100), nullable=True),
        sa.Column("confirmation_reference", sa.String(length=255), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("follow_up_date", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_applications_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["analysis_id"],
            ["match_analyses.id"],
            name="fk_applications_analysis_id_match_analyses",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_applications"),
        sa.UniqueConstraint("job_id", name="uq_applications_job_id"),
    )

    op.create_table(
        "outreach_emails",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("hr_name", sa.String(length=255), nullable=True),
        sa.Column("hr_role", sa.String(length=255), nullable=True),
        sa.Column("hr_email", sa.String(length=255), nullable=True),
        sa.Column("source_verification", sa.String(length=500), nullable=True),
        sa.Column("gmail_draft_id", sa.String(length=255), nullable=True),
        sa.Column("gmail_message_id", sa.String(length=255), nullable=True),
        sa.Column("subject", sa.String(length=500), nullable=True),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column("email_status", email_status_enum, nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name="fk_outreach_emails_application_id_applications",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_outreach_emails"),
    )


def downgrade() -> None:
    op.drop_table("outreach_emails")
    op.drop_table("applications")
    op.drop_table("match_analyses")
    op.drop_table("jobs")
    op.drop_table("master_profiles")
