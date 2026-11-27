import json
import re

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Application,
    ApplicationStatus,
    Job,
    MasterProfile,
    MatchAnalysis,
    MatchTier,
)
from app.schemas.ai_outputs import JobMatchResult
from app.schemas.profile import Profile
from app.services.ai.llm_router import generate_structured

SYSTEM_INSTRUCTION = """You assess a candidate's compatibility with one job.
Ground every score and skill claim strictly in verified skills, projects, and
education present in the candidate profile. Do not invent qualifications or
infer experience that is not explicitly supported.

Do not treat missing visa, country, or work-authorization information as proof
that the candidate is eligible. If a job's eligibility depends on information
the profile does not establish, mark eligibility false and clearly describe
the uncertainty in ineligibility_reasons; do not describe uncertainty as a
confirmed legal disqualification.

If the job requires more than two years of experience, requires onsite work or
relocation, or explicitly restricts hiring to US, UK, or EU residents or
citizens, mark is_eligible false and match_tier Ineligible. Use only the
provided candidate profile and job details. Return only the requested schema."""

_ONSITE_PATTERNS = (
    re.compile(
        r"\b(?:onsite|on-site|in-office|office-based)\s+"
        r"(?:role|work|required|only)\b",
        re.I,
    ),
    re.compile(r"\b(?:onsite|on-site|in-office)\b.{0,40}\b(?:required|mandatory|must)\b", re.I),
    re.compile(r"\b(?:required|mandatory|must)\b.{0,40}\b(?:onsite|on-site|in-office)\b", re.I),
    re.compile(
        r"\brequires?\s+(?:candidates?\s+to\s+)?work\s+"
        r"(?:onsite|on-site|in-office)\b",
        re.I,
    ),
)
_RELOCATION_PATTERNS = (
    re.compile(r"\brelocation\s+(?:is\s+)?(?:required|mandatory)\b", re.I),
    re.compile(
        r"\brequires?\s+(?:candidates?\s+to\s+)?relocation\b",
        re.I,
    ),
    re.compile(r"\bmust\s+relocate\b", re.I),
    re.compile(r"\brelocate\s+to\b", re.I),
)
_EXPERIENCE_REQUIREMENT = re.compile(
    r"\b(?:at least|minimum(?: of)?|more than|over|required)\s+"
    r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b"
    r"|\b(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?"
    r"(?:professional\s+|relevant\s+|work\s+)?experience\b",
    re.I,
)
_REGION_RESTRICTIONS = (
    re.compile(
        r"\b(?:US|USA|United States|UK|United Kingdom|EU)[ -]only\b",
        re.I,
    ),
    re.compile(
        r"\b(?:US|USA|United States)\s+(?:residents?|citizens?)\s+only\b",
        re.I,
    ),
    re.compile(
        r"\bonly\s+(?:US|USA|United States)\s+(?:residents?|citizens?)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:UK|United Kingdom)\s+(?:residents?|citizens?)\s+only\b",
        re.I,
    ),
    re.compile(
        r"\bonly\s+(?:UK|United Kingdom)\s+(?:residents?|citizens?)\b",
        re.I,
    ),
    re.compile(r"\bEU\s+(?:residents?|citizens?)\s+only\b", re.I),
    re.compile(r"\bonly\s+EU\s+(?:residents?|citizens?)\b", re.I),
    re.compile(
        r"\bresidents?\s+of\s+(?:the\s+)?"
        r"(?:US|USA|United States|UK|United Kingdom|EU)\s+only\b",
        re.I,
    ),
    re.compile(
        r"\b(?:must\s+)?reside\s+in\s+(?:the\s+)?"
        r"(?:US|USA|United States|UK|United Kingdom|EU)\b",
        re.I,
    ),
)
_AUTHORIZATION_REQUIREMENTS = re.compile(
    r"\b(?:must|requires?|needs?|required|mandatory)\b.{0,50}\b"
    r"(?:visa|work authori[sz]ation|right to work|"
    r"authori[sz]ed to work|work permit|sponsorship)\b"
    r"|\b(?:visa|work authori[sz]ation|right to work|work permit)\b"
    r".{0,30}\b(?:required|mandatory|necessary)\b"
    r"|\bvisa sponsorship\s+(?:is\s+)?(?:not offered|not provided|unavailable)\b",
    re.I,
)


class ActiveProfileNotFoundError(RuntimeError):
    pass


def _job_text(job: Job) -> str:
    return "\n".join(
        value
        for value in (
            job.job_title,
            job.location_raw or "",
            job.description_clean or job.description_raw or "",
        )
        if value
    )


def _mandatory_ineligibility_reasons(job: Job) -> list[str]:
    text = _job_text(job)
    reasons: list[str] = []
    experience_years = _required_experience_years(job)
    if experience_years is not None and experience_years > 2:
        reasons.append(
            f"The job requires at least {experience_years:g} years of experience, "
            "which exceeds the two-year eligibility limit."
        )
    if any(pattern.search(text) for pattern in _ONSITE_PATTERNS):
        reasons.append("The job requires onsite or in-office work.")
    if any(pattern.search(text) for pattern in _RELOCATION_PATTERNS):
        reasons.append("The job requires relocation.")
    if any(pattern.search(text) for pattern in _REGION_RESTRICTIONS):
        reasons.append(
            "The job restricts hiring to US, UK, or EU residents or citizens."
        )
    return reasons


def _authorization_is_unconfirmed(job: Job) -> bool:
    return bool(_AUTHORIZATION_REQUIREMENTS.search(_job_text(job)))


def _required_experience_years(job: Job) -> float | None:
    text = _job_text(job)
    if job.experience_min_years is not None:
        return job.experience_min_years
    for match in _EXPERIENCE_REQUIREMENT.finditer(text):
        years = float(match.group(1) or match.group(2))
        if years > 2:
            return years
    return None


def _result_for_job(
    result: JobMatchResult, job: Job
) -> JobMatchResult:
    reasons = list(result.ineligibility_reasons)
    reasons.extend(_mandatory_ineligibility_reasons(job))
    if _authorization_is_unconfirmed(job):
        reasons.append(
            "Work authorization or visa eligibility is unconfirmed because the "
            "candidate profile does not provide that information."
        )
    if (
        (not result.is_eligible or result.match_tier == "Ineligible")
        and not reasons
    ):
        reasons.append("Eligibility could not be confirmed from the provided details.")
    if reasons or not result.is_eligible or result.match_tier == "Ineligible":
        return result.model_copy(
            update={
                "is_eligible": False,
                "match_tier": "Ineligible",
                "ineligibility_reasons": list(dict.fromkeys(reasons)),
            }
        )
    return result


async def analyze_pending_jobs(
    session: AsyncSession, limit: int = 20
) -> list[MatchAnalysis]:
    profile = await session.scalar(
        select(MasterProfile)
        .where(MasterProfile.is_active.is_(True))
        .order_by(MasterProfile.created_at.desc())
        .limit(1)
    )
    if profile is None:
        raise ActiveProfileNotFoundError("No active master profile is available")
    try:
        candidate = Profile.model_validate(profile.parsed_json)
    except ValidationError as exc:
        raise ValueError("The active master profile contains invalid parsed_json") from exc

    existing_analysis = select(MatchAnalysis.id).where(
        MatchAnalysis.job_id == Job.id,
        MatchAnalysis.profile_id == profile.id,
    )
    jobs = (
        await session.scalars(
            select(Job)
            .where(~existing_analysis.exists())
            .order_by(Job.discovered_at.asc())
            .limit(limit)
        )
    ).all()

    analyses: list[MatchAnalysis] = []
    for job in jobs:
        candidate_facts = {
            "skills": candidate.skills,
            "projects": [
                project.model_dump(mode="json") for project in candidate.projects
            ],
            "education": [
                education.model_dump(mode="json")
                for education in candidate.education
            ],
        }
        job_details = {
            "title": job.job_title,
            "company": job.company_name,
            "location": job.location_raw,
            "remote": job.is_remote,
            "minimum_experience_years": job.experience_min_years,
            "description": job.description_clean or job.description_raw or "",
        }
        prompt = (
            "Assess this job against the candidate profile. Return the required "
            "structured result.\n\nCANDIDATE PROFILE:\n"
            f"{json.dumps(candidate_facts, ensure_ascii=True, indent=2)}"
            "\n\nJOB:\n"
            f"{json.dumps(job_details, ensure_ascii=True, indent=2)}"
        )
        result = await generate_structured(
            prompt=prompt,
            system_instruction=SYSTEM_INSTRUCTION,
            response_model=JobMatchResult,
        )
        result = _result_for_job(result, job)
        analysis = MatchAnalysis(
            job_id=job.id,
            profile_id=profile.id,
            match_score=result.match_score,
            match_tier=MatchTier(result.match_tier),
            is_eligible=result.is_eligible,
            ineligibility_reasons=result.ineligibility_reasons,
            matched_skills=result.matched_skills,
            missing_skills=result.missing_skills,
            score_explanation=result.score_explanation,
        )
        session.add(analysis)
        await session.flush()

        application = await session.scalar(
            select(Application).where(Application.job_id == job.id)
        )
        status = (
            ApplicationStatus.SHORTLISTED
            if result.is_eligible and result.match_score >= 75
            else ApplicationStatus.ANALYZED
        )
        if application is None:
            application = Application(
                job_id=job.id,
                analysis_id=analysis.id,
                status=status,
            )
            session.add(application)
        else:
            application.analysis_id = analysis.id
            application.status = status
        analyses.append(analysis)

    await session.commit()
    return analyses
