import hashlib
import json
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator

from argospipe.config import answers_path
from argospipe.llm.schemas import FieldAnswer

DEFAULT_ELIGIBILITY_PATTERNS = [
    r"authori[sz](ed|ation) to work|work (authori[sz]ation|permit)|right to work",
    r"autoriza(do|da|ción|cion) (para|a) trabajar|permiso (de trabajo|para trabajar)",
    r"\b(eligible|eligibility|permitted|permission|entitled) to (legally |lawfully )?work\b",
    r"\b(been employed (by|at)|(previously|ever|formerly) worked (for|at))\b",
    r"\bvisa\b|sponsor|patrocin",
    r"citizen|ciudadan|nacionalidad|nationality",
    r"\b(are|were) you (a |an )?(current |former )?employee|emplead[oa] de|trabaj(á|a)s en|"
    r"trabajaste en|worked (at|for) .{0,40}before",
    r"\brelatives?\b|related to (an?|any) (employee|person)|family member|parient|"
    r"\bfamiliar(es)? (que|en|trabaj)|conflict of interest|conflicto de inter",
    r"criminal|convict|antecedentes|background check",
    r"disabilit|discapacidad|veteran|veterano",
    r"gender|género|genero|\bsex\b|sexo|pronoun|pronombre",
    r"\brace\b|ethnic|étnic|etnic|raza",
    r"sexual orientation|orientaci(ó|o)n sexual",
    r"date of birth|fecha de nacimiento|\bage\b|\bedad\b|18 years|mayor de edad",
    r"non.?compete|no competencia|non.?disclosure",
    r"consent|consentimiento|i agree|acepto|privacy|privacidad|terms|t(é|e)rminos",
    r"relocat|reubic|mudarte|willing to move",
    r"security clearance",
]

LONG_TEXT_CHARS = 500
NATIVE_TYPES = {
    "text",
    "email",
    "tel",
    "url",
    "number",
    "date",
    "textarea",
    "select",
    "radio",
    "checkbox",
}

Mode = Literal["fill", "copy", "human"]
Source = Literal["fact", "profile", "llm", "guard"]


class Answers(BaseModel):
    facts: dict[str, str] = {}
    eligibility_patterns: list[str] = Field(default_factory=lambda: DEFAULT_ELIGIBILITY_PATTERNS)

    @field_validator("eligibility_patterns")
    @classmethod
    def _compiles(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"Bad eligibility pattern {pattern!r}: {exc}") from exc
        return patterns


class FormField(BaseModel):
    id: str = Field(min_length=1, max_length=200)
    label: str = Field(default="", max_length=2000)
    type: str = Field(default="text", max_length=40)
    options: list[str] = Field(default_factory=list, max_length=500)
    required: bool = False


class FieldResult(BaseModel):
    id: str
    label: str
    value: str | None
    mode: Mode
    source: Source


def load_answers(path: Path | None = None) -> Answers:
    path = path or answers_path()
    if not path.exists():
        return Answers()
    return Answers.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def answers_version(profile_version: str, answers: Answers) -> str:
    data = json.dumps([profile_version, answers.facts], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()[:16]


def fields_hash(fields: list[FormField]) -> str:
    data = json.dumps([field.model_dump() for field in fields], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()[:16]


def is_eligibility(field: FormField, patterns: list[str]) -> bool:
    text = field.label.casefold()
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


def split_fields(fields: list[FormField], answers: Answers) -> tuple[list[FormField], list[str]]:
    """Fields for the LLM, and ids that only the candidate answers (eligibility, file)."""
    for_llm: list[FormField] = []
    human: list[str] = []
    for field in fields:
        if field.type == "file" or is_eligibility(field, answers.eligibility_patterns):
            human.append(field.id)
        else:
            for_llm.append(field)
    return for_llm, human


def _mode_and_value(field: FormField, value: str) -> tuple[Mode, str]:
    if field.options:
        exact = next((o for o in field.options if o.casefold() == value.casefold()), None)
        if exact is None:
            return "copy", value
        value = exact
    if field.type not in NATIVE_TYPES or len(value) > LONG_TEXT_CHARS:
        return "copy", value
    return "fill", value


def merge(
    fields: list[FormField], human: list[str], llm_answers: list[FieldAnswer]
) -> list[FieldResult]:
    by_id = {answer.id: answer for answer in llm_answers}
    results = []
    for field in fields:
        answer = by_id.get(field.id)
        if field.id in human:
            results.append(FieldResult(**_base(field), value=None, mode="human", source="guard"))
        elif answer is None or answer.value is None or not answer.value.strip():
            results.append(FieldResult(**_base(field), value=None, mode="human", source="llm"))
        else:
            mode, value = _mode_and_value(field, answer.value.strip())
            results.append(
                FieldResult(**_base(field), value=value, mode=mode, source=answer.source)
            )
    return results


def _base(field: FormField) -> dict[str, str]:
    return {"id": field.id, "label": field.label}
