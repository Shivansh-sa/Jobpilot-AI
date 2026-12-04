from io import BytesIO
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

from app.core.config import BACKEND_DIR
from app.schemas.ai_outputs import TailoredDocumentResult
from app.schemas.profile import Profile

GENERATED_RESUMES_DIR = BACKEND_DIR / "generated_resumes"
_FONT_SIZES = (10, 9, 8, 7)
_PAGE_MARGIN = 34


def resolve_resume_pdf_path(path_value: str | None) -> Path | None:
    if not path_value:
        return None
    try:
        root = GENERATED_RESUMES_DIR.resolve()
        path = Path(path_value).resolve(strict=True)
        path.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    if path.suffix.lower() != ".pdf" or not path.is_file():
        return None
    return path


def _paragraph_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return " | ".join(str(item) for item in value)
    if isinstance(value, dict):
        return " | ".join(
            f"{key.replace('_', ' ').title()}: {item}"
            for key, item in value.items()
            if item not in (None, "")
        )
    return str(value or "")


def _add_paragraph(
    canvas: Canvas,
    text: str,
    x: float,
    y: float,
    width: float,
    style: ParagraphStyle,
    remaining_height: float,
) -> float | None:
    if not text.strip():
        return y
    paragraph = Paragraph(text, style)
    _, height = paragraph.wrap(width, remaining_height)
    if height > remaining_height:
        return None
    paragraph.drawOn(canvas, x, y - height)
    return y - height - style.spaceAfter


def _draw_resume(
    result: TailoredDocumentResult,
    profile: Profile,
    font_size: int,
    output: BytesIO,
) -> bool:
    page_width, page_height = A4
    x = _PAGE_MARGIN
    width = page_width - 2 * _PAGE_MARGIN
    y = page_height - _PAGE_MARGIN
    bottom = _PAGE_MARGIN
    canvas = Canvas(output, pagesize=A4, pageCompression=1)
    canvas.setTitle("Tailored Resume")
    canvas.setAuthor(profile.basics.name)

    name_style = ParagraphStyle(
        "Name",
        fontName="Helvetica-Bold",
        fontSize=font_size + 5,
        leading=font_size + 7,
        spaceAfter=2,
    )
    contact_style = ParagraphStyle(
        "Contact",
        fontName="Helvetica",
        fontSize=max(font_size - 1, 6),
        leading=max(font_size + 1, 7),
        spaceAfter=4,
    )
    heading_style = ParagraphStyle(
        "Heading",
        fontName="Helvetica-Bold",
        fontSize=font_size + 1,
        leading=font_size + 3,
        spaceBefore=3,
        spaceAfter=1,
    )
    body_style = ParagraphStyle(
        "Body",
        fontName="Helvetica",
        fontSize=font_size,
        leading=font_size + 1.5,
        spaceAfter=1,
    )
    detail_style = ParagraphStyle(
        "Detail",
        fontName="Helvetica",
        fontSize=max(font_size - 0.5, 6),
        leading=font_size + 0.5,
        leftIndent=8,
        spaceAfter=1,
    )

    def add(text: str, style: ParagraphStyle) -> bool:
        nonlocal y
        remaining_height = y - bottom
        next_y = _add_paragraph(
            canvas, text, x, y, width, style, remaining_height
        )
        if next_y is None:
            return False
        y = next_y
        return True

    contact_parts = [
        profile.basics.location,
        profile.basics.email,
        profile.basics.phone,
        *profile.basics.links,
    ]
    if not add(escape(profile.basics.name), name_style):
        return False
    if not add(escape(" | ".join(part for part in contact_parts if part)), contact_style):
        return False

    sections: list[tuple[str, list[str]]] = [
        ("Professional Summary", [escape(result.professional_summary)]),
        ("Skills", [escape(", ".join(result.selected_skills))]),
    ]

    experience_lines: list[str] = []
    for experience in result.tailored_experience[:5]:
        title = " — ".join(
            str(experience.get(key, "")).strip()
            for key in ("role", "company")
            if experience.get(key)
        )
        dates = " - ".join(
            str(experience.get(key, "")).strip()
            for key in ("start_date", "end_date")
            if experience.get(key)
        )
        if title and dates:
            title = f"{title} ({dates})"
        if title:
            experience_lines.append(f"<b>{escape(title)}</b>")
        bullets = experience.get("bullets", experience.get("description", []))
        if isinstance(bullets, str):
            bullets = [bullets]
        for bullet in bullets[:4] if isinstance(bullets, list) else []:
            experience_lines.append(f"• {escape(_paragraph_text(bullet))}")
    sections.append(("Experience", experience_lines))

    project_lines: list[str] = []
    for project in result.tailored_projects[:5]:
        name = escape(str(project.get("name", "")).strip())
        description = escape(
            _paragraph_text(
                project.get("description", project.get("bullets", ""))
            )
        )
        technologies = escape(_paragraph_text(project.get("technologies", [])))
        if name:
            project_lines.append(f"<b>{name}</b>")
        if description:
            project_lines.append(description)
        if technologies:
            project_lines.append(f"Technologies: {technologies}")
    sections.append(("Projects", project_lines))

    education_lines = []
    for education in profile.education[:4]:
        values = [
            education.degree,
            education.field_of_study,
            education.institution,
            education.year,
            education.location,
        ]
        line = " | ".join(escape(value) for value in values if value)
        if line:
            education_lines.append(line)
    sections.append(("Education", education_lines))

    for heading, lines in sections:
        if not lines:
            continue
        if not add(escape(heading.upper()), heading_style):
            return False
        for line in lines:
            if not add(line, detail_style if heading in {"Experience", "Projects"} else body_style):
                return False

    canvas.showPage()
    canvas.save()
    return True


def build_resume_pdf(
    result: TailoredDocumentResult,
    profile: Profile,
    application_id: str,
    output_dir: Path | None = None,
) -> str:
    directory = Path(output_dir) if output_dir is not None else GENERATED_RESUMES_DIR
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{application_id}_resume.pdf"

    for font_size in _FONT_SIZES:
        output = BytesIO()
        if _draw_resume(result, profile, font_size, output):
            destination.write_bytes(output.getvalue())
            return str(destination)
    raise ValueError("Resume content does not fit on a single ATS-friendly page")
