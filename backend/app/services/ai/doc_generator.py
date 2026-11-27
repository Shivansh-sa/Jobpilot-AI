import json

from app.db.models import Job
from app.schemas.ai_outputs import TailoredDocumentResult
from app.schemas.profile import Profile
from app.services.ai.llm_router import generate_structured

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


async def generate_tailored_document(
    profile: Profile, job: Job
) -> TailoredDocumentResult:
    job_facts = {
        "title": job.job_title,
        "company": job.company_name,
        "description": job.description_clean or job.description_raw or "",
    }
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
