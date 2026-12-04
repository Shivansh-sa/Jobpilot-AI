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
    target_salary: str = "Negotiable"
    salary_min: Optional[int] = Field(default=None, ge=0)
    salary_max: Optional[int] = Field(default=None, ge=0)
    currency: str = "INR"

    @field_validator("work_mode", mode="before")
    @classmethod
    def default_work_mode(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return "Remote"
        return value

    @field_validator("employment_type", mode="before")
    @classmethod
    def default_employment_type(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return "Full-time"
        return value

    @field_validator("currency", mode="before")
    @classmethod
    def default_currency(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return "INR"
        return value

    @field_validator("target_salary", mode="before")
    @classmethod
    def default_target_salary(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return "Negotiable"
        return value

    @field_validator("relocation", mode="before")
    @classmethod
    def default_relocation(cls, value: object) -> object:
        return False if value is None else value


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

    @field_validator("year", mode="before")
    @classmethod
    def coerce_year(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        if isinstance(value, (int, float)):
            return str(value)
        return value


class Certification(BaseModel):
    name: str
    issuer: Optional[str] = None
    year: Optional[str] = None

    @field_validator("year", mode="before")
    @classmethod
    def coerce_year(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        if isinstance(value, (int, float)):
            return str(value)
        return value


class Profile(BaseModel):
    basics: Basics
    target_roles: list[str] = Field(default_factory=list)
    preferences: Preferences = Field(default_factory=Preferences)
    skills: list[str] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)

    @field_validator("certifications", mode="before")
    @classmethod
    def coerce_certifications(cls, value: object) -> object:
        if value is None:
            return []
        if isinstance(value, list):
            return [
                {"name": item} if isinstance(item, str) else item
                for item in value
            ]
        return value
