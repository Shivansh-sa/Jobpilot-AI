import asyncio
import json
import re
from typing import Optional

from pydantic import ValidationError
from sqlalchemy import or_, select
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
from app.services.ai.analysis_runtime import (
    get_analysis_lock,
    set_analysis_running,
)
from app.services.ai.llm_router import generate_structured

SYSTEM_INSTRUCTION = """You assess a candidate's compatibility with one job.
Ground every score and skill claim strictly in verified skills, projects, and
education present in the candidate profile. Do not invent qualifications or
infer experience that is not explicitly supported.

The candidate is based in Lucknow / Varanasi, India and is targeting fresher,
internship, junior, and entry-level software, Python/backend, full-stack, and
AI/ML roles. The candidate is eligible for:
1. Any role located in India, including Lucknow, Delhi NCR, Bengaluru,
   Hyderabad, Pune, Mumbai, or India-wide.
2. Any remote role that is Worldwide, Anywhere, Global, APAC, or that does not
   restrict work authorization exclusively to US/EU/UK citizens or residents.

Mark is_eligible false only when the job explicitly requires US/UK/EU
citizenship or a US/UK/EU work permit, explicitly requires on-site presence
outside India, or strictly demands 3+ years of full-time experience. Do not
mark a role ineligible merely because location or work-authorization details
are missing. Prefer entry-level matches.

Use only the provided candidate profile and job details. Return only the
requested schema."""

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
    re.compile(
        r"\b(?:US|USA|United States|UK|United Kingdom|EU)[ -]based\b",
        re.I,
    ),
    re.compile(
        r"\bremote\s*(?:\(|-|–|within|in)\s*"
        r"(?:US|USA|United States|UK|United Kingdom|EU)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:must|requires?|required)\b.{0,50}\b"
        r"(?:authorized|eligible|right)\s+to\s+work\s+in\s+(?:the\s+)?"
        r"(?:US|USA|United States|UK|United Kingdom|EU)\b",
        re.I,
    ),
)
_AUTHORIZATION_REQUIREMENTS = re.compile(
    r"\b(?:must|requires?|needs?|required|mandatory)\b.{0,80}\b"
    r"(?:visa|work authori[sz]ation|right to work|"
    r"authori[sz]ed to work|work permit|sponsorship)\b"
    r".{0,50}\b(?:US|USA|U\.S\.|United States|UK|U\.K\.|United Kingdom|"
    r"EU|E\.U\.|European Union)\b"
    r"|\b(?:US|UK|EU)\s+(?:work\s+)?(?:visa|work permit|work authori[sz]ation)\b"
    r"|\bvisa sponsorship\s+(?:is\s+)?(?:not offered|not provided|unavailable)\b",
    re.I,
)

_INDIA_LOCATION = re.compile(
    r"\b(?:india|indian|bharat|lucknow|varanasi|delhi|ncr|new\s+delhi|"
    r"bengaluru|bangalore|hyderabad|pune|mumbai|noida|gurgaon|gurugram|"
    r"chennai|kolkata|ahmedabad|jaipur|chandigarh|indore|kochi)\b",
    re.I,
)
_FOREIGN_LOCATION = re.compile(
    r"\b(?:us|usa|u\.s\.|united\s+states|uk|u\.k\.|united\s+kingdom|"
    r"eu|e\.u\.|european\s+union|canada|australia|germany|france|"
    r"netherlands|singapore|dubai|uae|japan|brazil|mexico)\b",
    re.I,
)


ENTRY_LEVEL_KEYWORDS = (
    "intern",
    "internship",
    "entry level",
    "entry-level",
    "junior",
    "graduate",
    "trainee",
)
CORE_KEYWORDS = (
    "intern",
    "python",
    "backend",
    "full stack",
    "fullstack",
    "ai",
    "ml",
    "machine learning",
    "deep learning",
    "data science",
    "software engineer",
    "software developer",
    "fastapi",
    "flask",
    "api",
    "llm",
    "agent",
)
LLM_CONCURRENCY = 3
KEYWORD_CANDIDATE_LIMIT = 2000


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


def _onsite_outside_india(job: Job) -> bool:
    text = _job_text(job)
    if not any(pattern.search(text) for pattern in _ONSITE_PATTERNS):
        return False
    location = job.location_raw or ""
    if _INDIA_LOCATION.search(location):
        return False
    if _FOREIGN_LOCATION.search(location):
        return True
    return bool(
        _FOREIGN_LOCATION.search(text) and not _INDIA_LOCATION.search(text)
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
    if _onsite_outside_india(job):
        reasons.append("The job requires onsite or in-office work outside India.")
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


_TARGET_TOKEN_SPLIT = re.compile(r"[a-z0-9+#.]+")
_ENTRY_LEVEL_TOKEN_WORDS = {
    "intern",
    "internship",
    "entry",
    "level",
    "junior",
    "graduate",
    "trainee",
}


def _target_role_terms(candidate: Profile) -> list[str]:
    return sorted(
        {
            role.strip().lower()
            for role in candidate.target_roles
            if role.strip()
        }
    )


def _title_tech_terms(candidate: Profile) -> set[str]:
    terms = {keyword.lower() for keyword in CORE_KEYWORDS}
    terms.difference_update(ENTRY_LEVEL_KEYWORDS)
    for role in candidate.target_roles:
        for token in _TARGET_TOKEN_SPLIT.findall(role.lower()):
            if token not in _ENTRY_LEVEL_TOKEN_WORDS:
                terms.add(token)
    return terms


def _keyword_terms(candidate: Profile) -> list[str]:
    terms = {keyword.lower() for keyword in CORE_KEYWORDS}
    terms.update(ENTRY_LEVEL_KEYWORDS)
    terms.update(_target_role_terms(candidate))
    return sorted(terms)


def _keyword_candidates_condition(terms: list[str]):
    conditions = []
    for term in terms:
        pattern = f"%{term}%"
        conditions.append(Job.job_title.ilike(pattern))
        conditions.append(Job.description_clean.ilike(pattern))
        conditions.append(Job.description_raw.ilike(pattern))
    return or_(*conditions)


def _keyword_score(
    job: Job,
    terms: list[str],
    target_terms: list[str],
    title_tech_terms: set[str],
) -> tuple[int, int, int, bool]:
    title = (job.job_title or "").lower()
    description = (job.description_clean or job.description_raw or "").lower()
    entry_level_terms = set(ENTRY_LEVEL_KEYWORDS)
    target_term_set = set(target_terms)
    entry_score = 0
    target_score = 0
    tech_score = 0
    title_tech_match = any(
        re.search(rf"\b{re.escape(term)}\b", title)
        for term in title_tech_terms
    )

    for term in terms:
        pattern = rf"\b{re.escape(term)}\b"
        title_match = bool(re.search(pattern, title))
        description_match = bool(re.search(pattern, description))
        if term in entry_level_terms:
            if title_match:
                entry_score += 1
            continue
        if term in target_term_set:
            if title_match:
                target_score += 5
            if description_match:
                target_score += 2
            continue
        if title_match:
            tech_score += 3
        if description_match:
            tech_score += 1

    combined = entry_score * 100 + target_score * 10 + tech_score
    relevance = tech_score + target_score
    return combined, relevance, entry_score, title_tech_match


async def _select_pending_jobs(
    session: AsyncSession,
    existing_analysis,
    candidate: Profile,
    limit: int,
) -> list[Job]:
    terms = _keyword_terms(candidate)
    target_terms = _target_role_terms(candidate)
    title_tech_terms = _title_tech_terms(candidate)
    selected_ids: list = []

    if terms:
        keyword_condition = _keyword_candidates_condition(terms)
        candidate_limit = min(
            max(limit * 100, 1000), KEYWORD_CANDIDATE_LIMIT
        )
        keyword_jobs = (
            await session.scalars(
                select(Job)
                .where(~existing_analysis.exists(), keyword_condition)
                .order_by(Job.discovered_at.asc())
                .limit(candidate_limit)
            )
        ).all()
        scored = [
            (_keyword_score(job, terms, target_terms, title_tech_terms), job)
            for job in keyword_jobs
        ]
        ranked: list[tuple[int, Job]] = []
        for (
            combined,
            relevance,
            entry_score,
            title_tech_match,
        ), job in scored:
            if relevance <= 0:
                continue
            if entry_score > 0 and not title_tech_match:
                continue
            ranked.append((combined, job))
        ranked.sort(key=lambda item: (-item[0], item[1].discovered_at))
        selected_ids = [job.id for _, job in ranked[:limit]]

    locked_jobs: list[Job] = []
    if selected_ids:
        locked_jobs = list(
            (
                await session.scalars(
                    select(Job)
                    .where(
                        Job.id.in_(selected_ids),
                        ~existing_analysis.exists(),
                    )
                    .order_by(Job.discovered_at.asc())
                    .with_for_update(skip_locked=True)
                )
            ).all()
        )

    if len(locked_jobs) < limit:
        remaining = limit - len(locked_jobs)
        excluded_ids = [job.id for job in locked_jobs]
        fallback_statement = (
            select(Job)
            .where(~existing_analysis.exists())
            .order_by(Job.discovered_at.asc())
            .limit(remaining)
            .with_for_update(skip_locked=True)
        )
        if excluded_ids:
            fallback_statement = fallback_statement.where(
                Job.id.notin_(excluded_ids)
            )
        locked_jobs.extend((await session.scalars(fallback_statement)).all())

    return locked_jobs


async def _evaluate_job(
    job: Job,
    candidate_facts: dict,
    semaphore: asyncio.Semaphore,
) -> tuple[Job, JobMatchResult]:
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
    async with semaphore:
        result = await generate_structured(
            prompt=prompt,
            system_instruction=SYSTEM_INSTRUCTION,
            response_model=JobMatchResult,
        )
    return job, _result_for_job(result, job)


async def analyze_pending_jobs(
    session: AsyncSession,
    limit: int = 20,
    concurrency: Optional[int] = None,
) -> list[MatchAnalysis]:
    lock = get_analysis_lock()
    async with lock:
        set_analysis_running(True)
        try:
            return await _analyze_pending_jobs(
                session, limit=limit, concurrency=concurrency
            )
        finally:
            set_analysis_running(False)


async def _analyze_pending_jobs(
    session: AsyncSession,
    limit: int = 20,
    concurrency: Optional[int] = None,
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
    jobs = await _select_pending_jobs(
        session, existing_analysis, candidate, limit
    )

    candidate_facts = {
        "candidate_base": "Lucknow / Varanasi, India",
        "target_roles": candidate.target_roles,
        "skills": candidate.skills,
        "projects": [
            project.model_dump(mode="json") for project in candidate.projects
        ],
        "education": [
            education.model_dump(mode="json")
            for education in candidate.education
        ],
    }
    semaphore = asyncio.Semaphore(concurrency or LLM_CONCURRENCY)
    evaluations = await asyncio.gather(
        *(
            _evaluate_job(job, candidate_facts, semaphore)
            for job in jobs
        ),
        return_exceptions=True,
    )
    completed: list[tuple[Job, JobMatchResult]] = []
    for evaluation in evaluations:
        if isinstance(evaluation, BaseException):
            raise evaluation
        completed.append(evaluation)

    analyses: list[MatchAnalysis] = []
    for job, result in completed:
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
            if result.is_eligible and result.match_score >= 60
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
