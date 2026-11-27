import json

from app.db.models import Job
from app.schemas.ai_outputs import OutreachDraftResult
from app.schemas.profile import Profile
from app.services.ai.llm_router import generate_structured

OUTREACH_SYSTEM_INSTRUCTION = """Write a concise, professional HR outreach email
about the specific job provided. Use only its actual title, company, and the
candidate skills supplied. Do not invent experience, qualifications, outcomes,
or company facts. Do not include an email address, phone number, candidate
name, or unsupported skills. Return only the requested structured schema."""


async def write_outreach_draft(
    profile: Profile,
    job: Job,
    verified_skills: list[str],
    hr_name: str,
    hr_role: str | None,
) -> OutreachDraftResult:
    allowed_skills = {skill.casefold(): skill for skill in profile.skills}
    selected_skills = list(
        dict.fromkeys(
            allowed_skills[skill.casefold()]
            for skill in verified_skills
            if skill.casefold() in allowed_skills
        )
    )
    generated = await generate_structured(
        prompt=(
            "Draft a short outreach email requesting consideration for this "
            "specific role. Include a relevant connection to one or two of the "
            "verified candidate skills. Do not add a greeting or signature; "
            "those are added from trusted data after generation.\n\n"
            f"JOB:\n{json.dumps({'title': job.job_title, 'company': job.company_name}, indent=2)}"
            f"\nHR ROLE:\n{hr_role or 'Recruiter'}"
            f"\nVERIFIED SKILLS:\n{json.dumps(selected_skills)}"
        ),
        system_instruction=OUTREACH_SYSTEM_INSTRUCTION,
        response_model=OutreachDraftResult,
        temperature=0.2,
    )
    body = generated.body_text.strip()
    body = f"Hello {hr_name},\n\n{body}\n\nBest regards,\n{profile.basics.name}"
    return generated.model_copy(update={"body_text": body})
