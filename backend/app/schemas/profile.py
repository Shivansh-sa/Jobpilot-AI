from typing import Optional

from pydantic import BaseModel, Field, field_validator


class Basics(BaseModel):
    name: str
    location: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    headline: Optional[str] = None
    links: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def name_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class Preferences(BaseModel):
    work_mode: str = "Remote"
    employment_type: str = "Full-time"
    relocation: bool = False
    target_salary: str
    salary_min: Optional[int] = Field(default=None, ge=0)
    salary_max: Optional[int] = Field(default=None, ge=0)
    currency: str = "INR"


class Experience(BaseModel):
    role: str
    company: str
    description: list[str] = Field(default_factory=list)
    start_date: Optional[str] = None
    end_date: Optional[str] = None

    @field_validator("role", "company")
    @classmethod
    def required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value


class Project(BaseModel):
    name: str
    description: str
    technologies: list[str] = Field(default_factory=list)

    @field_validator("name", "description")
    @classmethod
    def required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value


class Education(BaseModel):
    institution: str
    degree: str
    field_of_study: Optional[str] = None
    year: Optional[str] = None
    location: Optional[str] = None


class Certification(BaseModel):
    name: str
    issuer: Optional[str] = None
    year: Optional[str] = None


class Profile(BaseModel):
    basics: Basics
    target_roles: list[str] = Field(default_factory=list)
    preferences: Preferences
    skills: list[str] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)
