from typing import Iterable, Optional

from sqlalchemy import and_, func, not_, or_

from app.db.models import Job
from app.services.discovery.relevance import (
    FRESHER_KEYWORDS,
    ROLE_AI_ML,
    ROLE_FULL_STACK,
    ROLE_PYTHON_BACKEND,
    ROLE_SOFTWARE_DEVELOPER,
    REGION_INDIA_REMOTE,
    REGION_LUCKNOW,
    REGION_WORLDWIDE_REMOTE,
)

INDIA_LOCATION_TERMS = (
    "india",
    "indian",
    "lucknow",
    "varanasi",
    "delhi",
    "ncr",
    "bengaluru",
    "bangalore",
    "hyderabad",
    "pune",
    "mumbai",
    "noida",
    "gurgaon",
    "gurugram",
    "chennai",
    "kolkata",
    "ahmedabad",
    "jaipur",
    "chandigarh",
    "indore",
    "kochi",
)

SENIOR_TITLE_TERMS = (
    "senior",
    "sr.",
    "staff",
    "principal",
    "lead",
    "manager",
    "director",
    "head of",
    "vp",
    "architect",
    " iii",
    " iv",
)

ROLE_TERMS = {
    ROLE_SOFTWARE_DEVELOPER: ("software", "developer", "engineer", "programmer", "sde"),
    ROLE_PYTHON_BACKEND: (
        "python",
        "backend",
        "back end",
        "django",
        "fastapi",
        "flask",
        "node",
        "rest api",
        "api",
    ),
    ROLE_FULL_STACK: ("full stack", "fullstack", "full-stack"),
    ROLE_AI_ML: (
        "ai",
        "ml",
        "machine learning",
        "deep learning",
        "data science",
        "llm",
        "tensorflow",
        "keras",
        "opencv",
        "yolo",
    ),
}


def _ilike_any(column, terms: Iterable[str]):
    return or_(
        *(
            func.coalesce(column, "").ilike(f"%{term}%")
            for term in terms
        )
    )


def _text_condition(terms: Iterable[str]):
    return or_(
        _ilike_any(Job.job_title, terms),
        _ilike_any(Job.description_clean, terms),
        _ilike_any(Job.description_raw, terms),
    )


def region_condition(region: Optional[str]):
    if not region:
        return None
    normalized = region.strip().lower()
    if normalized in {"", "all", "all regions"}:
        return None

    lucknow = _text_condition(("lucknow",))
    india = or_(
        _ilike_any(Job.location_raw, INDIA_LOCATION_TERMS),
        _text_condition(INDIA_LOCATION_TERMS),
    )

    if normalized == REGION_LUCKNOW.lower():
        return lucknow
    if normalized in {
        REGION_INDIA_REMOTE.lower(),
        "india",
        "india remote",
    }:
        return and_(Job.is_remote.is_(True), india)
    if normalized in {
        REGION_WORLDWIDE_REMOTE.lower(),
        "worldwide",
        "worldwide remote",
        "remote",
    }:
        return and_(Job.is_remote.is_(True), not_(or_(lucknow, india)))
    return None


def role_category_condition(role_category: Optional[str]):
    if not role_category:
        return None
    normalized = role_category.strip().lower()
    if normalized in {"", "all", "all roles"}:
        return None

    terms = None
    for category, category_terms in ROLE_TERMS.items():
        if normalized == category.lower():
            terms = category_terms
            break
    if terms is None:
        if "software" in normalized:
            terms = ROLE_TERMS[ROLE_SOFTWARE_DEVELOPER]
        elif "python" in normalized or "backend" in normalized:
            terms = ROLE_TERMS[ROLE_PYTHON_BACKEND]
        elif "full" in normalized:
            terms = ROLE_TERMS[ROLE_FULL_STACK]
        elif "ai" in normalized or "ml" in normalized:
            terms = ROLE_TERMS[ROLE_AI_ML]
    if terms is None:
        return None
    return _text_condition(terms)


def fresher_condition():
    keywords = or_(
        _text_condition(FRESHER_KEYWORDS),
        _text_condition(("0-1", "0-2", "0 - 1", "0 - 2")),
    )
    experience = Job.experience_min_years <= 2
    senior_title = _ilike_any(Job.job_title, SENIOR_TITLE_TERMS)
    return and_(or_(keywords, experience), not_(senior_title))
