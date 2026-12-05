import json
import logging
import re

from app.db.models import Job
from app.schemas.ai_outputs import OutreachDraftResult, TailoredDocumentResult
from app.schemas.profile import Profile
from app.services.ai.llm_router import generate_structured

logger = logging.getLogger(__name__)

DOCUMENT_SYSTEM_INSTRUCTION = """Tailor resume content and a cover letter for the
provided job using only the verified candidate facts supplied. Never invent
skills, credentials, dates, employers, education, achievements, metrics, or
responsibilities. You may rephrase existing experience and project descriptions
but must preserve their meaning. Select skills only from the provided skills
list. Keep the summary factual and concise, and write a concise job-specific
cover letter without adding the candidate's name or contact details. Return
only the requested structured schema."""


def _verified_profile_facts(profile: Profile) -> dict:
    return {
        "skills": profile.skills,
        "experience": [
            item.model_dump(mode="json") for item in profile.experience
        ],
        "projects": [item.model_dump(mode="json") for item in profile.projects],
        "education": [item.model_dump(mode="json") for item in profile.education],
        "certifications": [
            item.model_dump(mode="json") for item in profile.certifications
        ],
    }


def _job_terms(job: Job) -> set[str]:
    text = " ".join(
        (
            job.job_title,
            job.company_name,
            job.description_clean or job.description_raw or "",
        )
    ).casefold()
    stop_words = {
        "and", "are", "for", "from", "job", "our", "the", "this", "with",
    }
    return {
        term
        for term in re.findall(r"[a-z0-9+#.]+", text)
        if len(term) > 1 and term not in stop_words
    }


def _relevance_score(value: str, terms: set[str]) -> int:
    return len(set(re.findall(r"[a-z0-9+#.]+", value.casefold())) & terms)


def _deterministic_document(
    profile: Profile,
    job: Job,
) -> TailoredDocumentResult:
    terms = _job_terms(job)
    ranked_skills = sorted(
        (
            (_relevance_score(skill, terms), index, skill)
            for index, skill in enumerate(profile.skills)
        ),
        key=lambda item: (-item[0], item[1]),
    )
    selected_skills = [
        skill for score, _, skill in ranked_skills if score > 0
    ]

    experience = sorted(
        enumerate(profile.experience),
        key=lambda item: (
            -_relevance_score(
                " ".join(
                    (
                        item[1].role,
                        item[1].company,
                        *item[1].description,
                    )
                ),
                terms,
            ),
            item[0],
        ),
    )
    projects = sorted(
        enumerate(profile.projects),
        key=lambda item: (
            -_relevance_score(
                " ".join(
                    (
                        item[1].name,
                        item[1].description,
                        *item[1].technologies,
                    )
                ),
                terms,
            ),
            item[0],
        ),
    )
    tailored_experience = [
        {
            "role": item.role,
            "company": item.company,
            "start_date": item.start_date or "",
            "end_date": item.end_date or "",
            "bullets": item.description,
        }
        for _, item in experience[:5]
    ]
    tailored_projects = [
        {
            "name": item.name,
            "description": item.description,
            "technologies": item.technologies,
        }
        for _, item in projects[:5]
    ]

    highlights: list[str] = []
    if selected_skills:
        highlights.append(f"skills in {', '.join(selected_skills[:5])}")
    if experience:
        item = experience[0][1]
        highlights.append(f"experience as {item.role} at {item.company}")
    if projects:
        highlights.append(f"projects such as {projects[0][1].name}")
    background = "; ".join(highlights)

    summary = (
        f"Candidate pursuing the {job.job_title} role at {job.company_name}."
    )
    if background:
        summary += f" Relevant verified background includes {background}."

    cover_letter = (
        f"Dear Hiring Team,\n\n"
        f"I am interested in the {job.job_title} position at "
        f"{job.company_name}."
    )
    if background:
        cover_letter += f" My background includes {background}."
    cover_letter += (
        f"\n\nI would welcome the opportunity to discuss how my background "
        f"may support the {job.job_title} role."
    )

    return TailoredDocumentResult(
        professional_summary=summary,
        selected_skills=selected_skills,
        tailored_experience=tailored_experience,
        tailored_projects=tailored_projects,
        cover_letter_text=cover_letter,
    )


def generate_cold_email(profile: Profile, job: Job) -> OutreachDraftResult:
    title = " ".join(job.job_title.split()[:12])
    company = " ".join(job.company_name.split()[:8])
    name = " ".join(profile.basics.name.split()[:5])
    subject = f"{title} at {company} — Python, FastAPI & AI"
    body = f"""Hello Hiring Team,

I’m reaching out about the {title} role at {company}. I’m {name}, a software developer focused on Python, FastAPI, and AI. My experience includes building Propques CRM and participating in the ISRO Hackathon, where I applied engineering skills to real technical challenges.

I’m interested in learning what your team needs most in this role and whether my background could be useful. I enjoy turning product requirements into reliable APIs and practical AI features, while keeping implementation clear, maintainable, and focused on users.

I’ve attached a tailored resume with relevant skills, projects, and experience for a quick review. If the role is still open and my profile looks relevant, would you be open to a brief conversation next week? I’d be glad to share more context about Propques CRM, the hackathon, or my FastAPI work.

Thank you for your time and consideration.

Best regards,
{name}"""
    word_count = len(re.findall(r"\b[\w+#.-]+\b", body))
    if not 120 <= word_count <= 160:
        raise ValueError(
            f"Cold email template must contain 120–160 words; got {word_count}"
        )
    return OutreachDraftResult(subject=subject, body_text=body)


async def generate_tailored_document(
    profile: Profile, job: Job
) -> TailoredDocumentResult:
    job_facts = {
        "title": job.job_title,
        "company": job.company_name,
        "description": job.description_clean or job.description_raw or "",
    }
    try:
        result = await generate_structured(
            prompt=(
                "Create a factual, tailored resume summary, selected skills, "
                "experience and project entries, and a concise cover letter.\n\n"
                "VERIFIED CANDIDATE FACTS:\n"
                f"{json.dumps(_verified_profile_facts(profile), ensure_ascii=True, indent=2)}"
                "\n\nJOB:\n"
                f"{json.dumps(job_facts, ensure_ascii=True, indent=2)}"
            ),
            system_instruction=DOCUMENT_SYSTEM_INSTRUCTION,
            response_model=TailoredDocumentResult,
            temperature=0.1,
        )
    except Exception:
        logger.warning(
            "Structured document generation failed; using verified profile fallback",
            exc_info=True,
        )
        result = _deterministic_document(profile, job)

    verified_skills = {skill.casefold(): skill for skill in profile.skills}
    selected_skills: list[str] = []
    seen_skills: set[str] = set()
    for skill in result.selected_skills:
        normalized = skill.strip().casefold()
        verified_skill = verified_skills.get(normalized)
        if verified_skill and normalized not in seen_skills:
            selected_skills.append(verified_skill)
            seen_skills.add(normalized)

    cover_letter = result.cover_letter_text.strip()
    signature = f"Sincerely,\n{profile.basics.name}"
    if cover_letter:
        cover_letter = f"{cover_letter}\n\n{signature}"
    else:
        cover_letter = signature
    return result.model_copy(
        update={
            "selected_skills": selected_skills,
            "cover_letter_text": cover_letter,
        }
    )
