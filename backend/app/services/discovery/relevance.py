import re
from typing import Iterable, Optional, Sequence

DOMAIN_KEYWORDS: tuple[str, ...] = (
    "python",
    "backend",
    "back end",
    "full stack",
    "fullstack",
    "software",
    "developer",
    "engineer",
    "ai",
    "ml",
    "machine learning",
    "deep learning",
    "data",
    "fastapi",
    "flask",
    "react",
    "node",
    "llm",
    "intern",
)

SENIOR_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsenior\b", re.IGNORECASE),
    re.compile(r"\bsr\.?\b", re.IGNORECASE),
    re.compile(r"\bstaff\b", re.IGNORECASE),
    re.compile(r"\bprincipal\b", re.IGNORECASE),
    re.compile(r"\blead\b", re.IGNORECASE),
    re.compile(r"\bmanager\b", re.IGNORECASE),
    re.compile(r"\bdirector\b", re.IGNORECASE),
    re.compile(r"\bhead\s+of\b", re.IGNORECASE),
    re.compile(r"\bvp\b", re.IGNORECASE),
    re.compile(r"\bvice\s+president\b", re.IGNORECASE),
    re.compile(r"\barchitect\b", re.IGNORECASE),
    re.compile(r"\biii\b", re.IGNORECASE),
    re.compile(r"\biv\b", re.IGNORECASE),
)

EXCESS_EXPERIENCE_PATTERN = re.compile(
    r"\b(?:3|4|5|6|7|8)\s*\+\s*(?:years?|yrs?)\b"
    r"|\b(?:at\s+least|minimum(?:\s+of)?|requires?|required|more\s+than|over)"
    r"\s+(?:3|4|5|6|7|8)\s*\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)

FRESHER_KEYWORDS: tuple[str, ...] = (
    "intern",
    "internship",
    "fresher",
    "graduate",
    "trainee",
    "entry",
    "entry level",
    "entry-level",
    "junior",
    "associate",
)

UNPAID_PATTERN = re.compile(
    r"\b(?:unpaid|commission[- ]only|commission[- ]based|no\s+salary|"
    r"volunteer(?:ship)?)\b",
    re.IGNORECASE,
)

LUCKNOW_PATTERN = re.compile(r"\blucknow\b", re.IGNORECASE)

INDIA_LOCATION_PATTERN = re.compile(
    r"\b(?:india|indian|bharat|lucknow|varanasi|delhi|ncr|new\s+delhi|"
    r"bengaluru|bangalore|hyderabad|pune|mumbai|noida|gurgaon|gurugram|"
    r"chennai|kolkata|ahmedabad|jaipur|chandigarh|indore|kochi)\b",
    re.IGNORECASE,
)

WORLDWIDE_PATTERN = re.compile(
    r"\b(?:worldwide|world-wide|anywhere|global|globally|international|"
    r"apac|asia|remote)\b",
    re.IGNORECASE,
)

FOREIGN_LOCATION_PATTERN = re.compile(
    r"\b(?:us|usa|u\.s\.|united\s+states|uk|u\.k\.|united\s+kingdom|"
    r"eu|e\.u\.|european\s+union|canada|australia|germany|france|"
    r"netherlands|singapore|dubai|uae|japan|brazil|mexico|"
    r"new\s+york|san\s+francisco|los\s+angeles|seattle|boston|austin|"
    r"chicago|toronto|vancouver|london|berlin|munich|paris|"
    r"amsterdam|dublin|sydney|melbourne|tokyo|seoul)\b",
    re.IGNORECASE,
)

ARTICLE_TITLE_PATTERN = re.compile(
    r"\b(?:salary|salaries|how\s+to|top\s+\d+|best\s+\d+|guide|"
    r"career|hiring\s+trends?|jobs?\s+in|job\s+openings?\s+in|"
    r"recruitment|interview\s+questions?|roadmap|skills?|eligibility|"
    r"apply\s+online|notification|syllabus|admit\s+card|results?|"
    r"courses?|training|bootcamp|vacancy\s+update|careers?\s+at)\b",
    re.IGNORECASE,
)

REGION_LUCKNOW = "Lucknow"
REGION_INDIA_REMOTE = "India Remote"
REGION_WORLDWIDE_REMOTE = "Worldwide Remote"
REGION_OTHER = "Other"

ROLE_ALL = "All Roles"
ROLE_SOFTWARE_DEVELOPER = "Software Developer"
ROLE_PYTHON_BACKEND = "Python / Backend"
ROLE_FULL_STACK = "Full Stack"
ROLE_AI_ML = "AI / ML"
ROLE_OTHER = "Other"

_FULL_STACK_PATTERN = re.compile(
    r"\b(?:full\s*stack|fullstack|full-stack)\b", re.IGNORECASE
)
_PYTHON_BACKEND_PATTERN = re.compile(
    r"\b(?:python|backend|back\s+end|django|fastapi|flask|node|node\.js|"
    r"rest\s*api|api)\b",
    re.IGNORECASE,
)
_AI_ML_PATTERN = re.compile(
    r"\b(?:ai|ml|machine\s+learning|deep\s+learning|data\s+science|"
    r"llm|tensorflow|keras|opencv|yolo|artificial\s+intelligence)\b",
    re.IGNORECASE,
)
_SOFTWARE_PATTERN = re.compile(
    r"\b(?:software|developer|engineer|programmer|sde)\b", re.IGNORECASE
)

_ROLE_STOPWORDS = {
    "and",
    "the",
    "of",
    "for",
    "with",
    "remote",
    "only",
    "level",
    "entry",
    "junior",
    "intern",
    "internship",
    "graduate",
    "trainee",
}

_TOKEN_SPLIT = re.compile(r"[a-z0-9+#.]+")


def _keyword_pattern(keyword: str) -> re.Pattern[str]:
    escaped = re.escape(keyword.strip().lower())
    return re.compile(
        rf"(?<![a-z0-9]){escaped}(?![a-z0-9])",
        re.IGNORECASE,
    )


def build_relevance_keywords(
    target_roles: Optional[Sequence[str]] = None,
    skills: Optional[Sequence[str]] = None,
) -> list[str]:
    keywords = {keyword.lower() for keyword in DOMAIN_KEYWORDS}

    for role in target_roles or []:
        if not isinstance(role, str):
            continue
        for token in _TOKEN_SPLIT.findall(role.lower()):
            if len(token) >= 2 and token not in _ROLE_STOPWORDS:
                keywords.add(token)

    for skill in skills or []:
        if not isinstance(skill, str):
            continue
        for token in _TOKEN_SPLIT.findall(skill.lower()):
            if len(token) >= 2 and token not in _ROLE_STOPWORDS:
                keywords.add(token)

    return sorted(keywords)


def is_senior_title(title: Optional[str]) -> bool:
    if not title:
        return False
    return any(pattern.search(title) for pattern in SENIOR_TITLE_PATTERNS)


def is_article_title(title: Optional[str]) -> bool:
    if not title:
        return False
    return bool(ARTICLE_TITLE_PATTERN.search(title))


def requires_excess_experience(text: Optional[str]) -> bool:
    if not text:
        return False
    return bool(EXCESS_EXPERIENCE_PATTERN.search(text))


def is_unpaid_or_commission_only(text: Optional[str]) -> bool:
    if not text:
        return False
    return bool(UNPAID_PATTERN.search(text))


def has_domain_match(
    title: Optional[str],
    description: Optional[str],
    keywords: Optional[Iterable[str]] = None,
) -> bool:
    combined = " ".join(part for part in (title, description) if part)
    if not combined:
        return False
    for keyword in keywords or DOMAIN_KEYWORDS:
        if _keyword_pattern(keyword).search(combined):
            return True
    return False


def _has_fresher_keyword(text: str) -> bool:
    for keyword in FRESHER_KEYWORDS:
        if _keyword_pattern(keyword).search(text):
            return True
    return bool(re.search(r"\b0\s*[-–]\s*[12]\s*(?:years?|yrs?)\b", text, re.I))


def is_entry_level(
    title: Optional[str],
    description: Optional[str],
    experience_min_years: Optional[float] = None,
) -> bool:
    if is_senior_title(title):
        return False
    text = " ".join(part for part in (title, description) if part)
    if _has_fresher_keyword(text):
        return True
    if experience_min_years is not None and experience_min_years <= 2:
        return True
    return False


def evaluate_relevance(
    *,
    title: Optional[str],
    company_name: Optional[str],
    apply_url: Optional[str],
    job_url: Optional[str],
    description: Optional[str],
    experience_min_years: Optional[float] = None,
    keywords: Optional[Iterable[str]] = None,
) -> list[str]:
    reasons: list[str] = []

    if not (title or "").strip():
        reasons.append("Missing job title")
    if not (company_name or "").strip():
        reasons.append("Missing company name")
    if not ((apply_url or "").strip() or (job_url or "").strip()):
        reasons.append("Missing apply URL")

    text = " ".join(part for part in (title, description) if part)

    if is_senior_title(title):
        reasons.append("Senior/leadership role title")

    if experience_min_years is not None and experience_min_years > 2:
        reasons.append(
            f"Requires >2 years experience ({experience_min_years:g}+)"
        )
    elif requires_excess_experience(description):
        reasons.append("Requires 3+ years experience")

    if is_unpaid_or_commission_only(text):
        reasons.append("Unpaid/commission-only role")

    if not has_domain_match(title, description, keywords):
        reasons.append("Unrelated to software/AI/data engineering")

    return reasons


def has_india_location(text: Optional[str]) -> bool:
    return bool(text and INDIA_LOCATION_PATTERN.search(text))


def has_foreign_location(text: Optional[str]) -> bool:
    return bool(text and FOREIGN_LOCATION_PATTERN.search(text))


def is_location_outside_india(
    location: Optional[str], description: Optional[str] = None
) -> bool:
    location_text = location or ""
    combined = " ".join(part for part in (location, description) if part)
    if has_india_location(location_text):
        return False
    if has_foreign_location(location_text):
        return True
    return has_foreign_location(combined) and not has_india_location(combined)


def classify_region(
    location: Optional[str],
    title: Optional[str] = None,
    description: Optional[str] = None,
    is_remote: bool = False,
) -> str:
    text = " ".join(part for part in (title, location, description) if part)
    if LUCKNOW_PATTERN.search(text):
        return REGION_LUCKNOW

    india = has_india_location(location) or has_india_location(text)
    foreign = has_foreign_location(location) or (
        has_foreign_location(text) and not india
    )
    if is_remote:
        if india:
            return REGION_INDIA_REMOTE
        if foreign:
            return REGION_OTHER
        return REGION_WORLDWIDE_REMOTE

    if india:
        return REGION_OTHER
    return REGION_OTHER


def classify_role_category(
    title: Optional[str], description: Optional[str] = None
) -> str:
    text = " ".join(part for part in (title, description) if part)
    if not text:
        return ROLE_OTHER
    if _AI_ML_PATTERN.search(text):
        return ROLE_AI_ML
    if _FULL_STACK_PATTERN.search(text):
        return ROLE_FULL_STACK
    if _PYTHON_BACKEND_PATTERN.search(text):
        return ROLE_PYTHON_BACKEND
    if _SOFTWARE_PATTERN.search(text):
        return ROLE_SOFTWARE_DEVELOPER
    return ROLE_OTHER


def is_fresher(
    title: Optional[str],
    description: Optional[str],
    experience_min_years: Optional[float] = None,
) -> bool:
    return is_entry_level(title, description, experience_min_years)
