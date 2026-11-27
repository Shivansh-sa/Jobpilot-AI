import re
from pathlib import Path
from typing import Optional

from app.core.config import settings
from app.schemas.profile import (
    Basics,
    Certification,
    Education,
    Experience,
    Preferences,
    Profile,
    Project,
)

SECTION_HEADING = re.compile(r"^##\s+(?P<title>[^#].*?)\s*$")
SUBSECTION_HEADING = re.compile(r"^###\s+(?P<title>.+?)\s*$")
BULLET = re.compile(r"^\s*[-*]\s+(?P<content>.+?)\s*$")
KEY_VALUE = re.compile(
    r"^(?P<key>[A-Za-z0-9 _/&()\-]+?)\s*:\s*(?P<value>.+)$"
)

BASICS_KEYS = {"name", "location", "email", "phone", "headline"}
PREFERENCE_KEYS = {
    "work_mode",
    "employment_type",
    "relocation",
    "target_salary",
    "currency",
}
EXPERIENCE_KEYS = {"company", "role", "start_date", "end_date"}
PROJECT_KEYS = {"name", "description", "technologies"}
EDUCATION_KEYS = {"institution", "degree", "field_of_study", "year", "location"}
CERTIFICATION_KEYS = {"name", "issuer", "year"}


def _normalize_key(key: str) -> str:
    return key.strip().lower().replace("-", "_").replace(" ", "_")


def _split_sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: Optional[str] = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        heading = SECTION_HEADING.match(line)
        if heading:
            current = heading.group("title").strip().lower()
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)
    return sections


def _split_subsections(lines: list[str]) -> list[tuple[str, list[str]]]:
    subsections: list[tuple[str, list[str]]] = []
    current_title: Optional[str] = None
    current_lines: list[str] = []
    for line in lines:
        heading = SUBSECTION_HEADING.match(line)
        if heading:
            if current_title is not None:
                subsections.append((current_title, current_lines))
            current_title = heading.group("title").strip()
            current_lines = []
        elif current_title is not None:
            current_lines.append(line)
    if current_title is not None:
        subsections.append((current_title, current_lines))
    return subsections


def _bullets(lines: list[str]) -> list[str]:
    return [match.group("content").strip() for line in lines if (match := BULLET.match(line))]


def _bullets_with_keys(
    lines: list[str], allowed_keys: set[str]
) -> tuple[dict[str, str], list[str]]:
    values: dict[str, str] = {}
    free_text: list[str] = []
    for content in _bullets(lines):
        match = KEY_VALUE.match(content)
        if match:
            key = _normalize_key(match.group("key"))
            if key in allowed_keys:
                values[key] = match.group("value").strip()
                continue
        free_text.append(content)
    return values, free_text


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"true", "yes", "y", "1"}:
        return True
    if normalized in {"false", "no", "n", "0", "no relocation", "not willing"}:
        return False
    raise ValueError(f"Invalid boolean value: {value!r}")


def _parse_salary_range(value: str) -> tuple[Optional[int], Optional[int]]:
    numbers = re.findall(r"\d[\d,]*", value)
    if not numbers:
        return None, None
    amounts = [int(number.replace(",", "")) for number in numbers]
    if len(amounts) == 1:
        return amounts[0], amounts[0]
    return min(amounts[0], amounts[1]), max(amounts[0], amounts[1])


def _require(sections: dict[str, list[str]], name: str) -> list[str]:
    if name not in sections:
        raise ValueError(f"master.md is missing required section: ## {name.title()}")
    return sections[name]


def _parse_basics(lines: list[str]) -> Basics:
    values, _ = _bullets_with_keys(lines, BASICS_KEYS)
    if "name" not in values:
        raise ValueError("master.md Basics section must define name")
    return Basics(
        name=values["name"],
        location=values.get("location"),
        email=values.get("email"),
        phone=values.get("phone"),
        headline=values.get("headline"),
    )


def _parse_target_roles(lines: list[str]) -> list[str]:
    return _bullets(lines)


def _parse_preferences(lines: list[str]) -> Preferences:
    values, _ = _bullets_with_keys(lines, PREFERENCE_KEYS)
    target_salary = values.get("target_salary")
    if not target_salary:
        raise ValueError("master.md Preferences section must define target_salary")
    salary_min, salary_max = _parse_salary_range(target_salary)
    return Preferences(
        work_mode=values.get("work_mode", "Remote"),
        employment_type=values.get("employment_type", "Full-time"),
        relocation=_parse_bool(values.get("relocation", "false")),
        target_salary=target_salary,
        salary_min=salary_min,
        salary_max=salary_max,
        currency=values.get("currency", "INR"),
    )


def _parse_skills(lines: list[str]) -> list[str]:
    return _bullets(lines)


def _parse_experience(lines: list[str]) -> list[Experience]:
    experiences: list[Experience] = []
    for title, subsection_lines in _split_subsections(lines):
        values, free_text = _bullets_with_keys(subsection_lines, EXPERIENCE_KEYS)
        company = values.get("company")
        if not company:
            raise ValueError(f"Experience entry {title!r} must define company")
        experiences.append(
            Experience(
                role=values.get("role", title),
                company=company,
                description=free_text,
                start_date=values.get("start_date"),
                end_date=values.get("end_date"),
            )
        )
    return experiences


def _parse_projects(lines: list[str]) -> list[Project]:
    projects: list[Project] = []
    for title, subsection_lines in _split_subsections(lines):
        values, free_text = _bullets_with_keys(subsection_lines, PROJECT_KEYS)
        name = values.get("name", title)
        description = values.get("description") or " ".join(free_text).strip()
        if not description:
            raise ValueError(f"Project entry {name!r} must define a description")
        projects.append(
            Project(
                name=name,
                description=description,
                technologies=_split_csv(values.get("technologies", "")),
            )
        )
    return projects


def _parse_education(lines: list[str]) -> list[Education]:
    education: list[Education] = []
    for title, subsection_lines in _split_subsections(lines):
        values, _ = _bullets_with_keys(subsection_lines, EDUCATION_KEYS)
        degree = values.get("degree")
        if not degree:
            raise ValueError(f"Education entry {title!r} must define degree")
        education.append(
            Education(
                institution=values.get("institution", title),
                degree=degree,
                field_of_study=values.get("field_of_study"),
                year=values.get("year"),
                location=values.get("location"),
            )
        )
    return education


def _parse_certifications(lines: list[str]) -> list[Certification]:
    certifications: list[Certification] = []
    for content in _bullets(lines):
        if content.strip().lower() in {"none", "n/a", "na", "-"}:
            continue
        match = KEY_VALUE.match(content)
        if match and _normalize_key(match.group("key")) == "name":
            certifications.append(
                Certification(name=match.group("value").strip())
            )
            continue
        certifications.append(Certification(name=content.strip()))
    return certifications


def parse_profile_text(text: str) -> Profile:
    sections = _split_sections(text)
    return Profile(
        basics=_parse_basics(_require(sections, "basics")),
        target_roles=_parse_target_roles(_require(sections, "target roles")),
        preferences=_parse_preferences(_require(sections, "preferences")),
        skills=_parse_skills(_require(sections, "skills")),
        experience=_parse_experience(sections.get("experience", [])),
        projects=_parse_projects(sections.get("projects", [])),
        education=_parse_education(sections.get("education", [])),
        certifications=_parse_certifications(sections.get("certifications", [])),
    )


def parse_master_profile(path: Optional[str | Path] = None) -> Profile:
    profile_path = Path(path) if path is not None else Path(settings.MASTER_PROFILE_PATH)
    if not profile_path.exists():
        raise FileNotFoundError(f"Master profile not found: {profile_path}")
    return parse_profile_text(profile_path.read_text(encoding="utf-8"))
