from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class JobMatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    match_score: int = Field(ge=0, le=100)
    match_tier: Literal["Strong", "Moderate", "Weak", "Ineligible"]
    is_eligible: bool
    ineligibility_reasons: list[str]
    matched_skills: list[str]
    missing_skills: list[str]
    score_explanation: str


class TailoredDocumentResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    professional_summary: str
    selected_skills: list[str]
    tailored_experience: list[dict[str, Any]]
    tailored_projects: list[dict[str, Any]]
    cover_letter_text: str


class OutreachDraftResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str
    body_text: str
