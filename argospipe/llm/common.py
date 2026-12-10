import json
from importlib.resources import files

from argospipe.config import CandidateProfile, ModelPrice, Preferences
from argospipe.core.models import JobRecord
from argospipe.llm.provider import Usage

PROMPT_VERSION = "match_v2"
KIT_PROMPT_VERSION = "kit_v1"
FILL_PROMPT_VERSION = "fill_v1"
MAX_JOB_CHARS = 6000
LLM_TIMEOUT_S = 60.0
LLM_MAX_RETRIES = 1


class LLMOutputError(Exception):
    def __init__(self, usage: Usage) -> None:
        super().__init__("LLM tool output failed validation twice")
        self.usage = usage


def load_prompt(name: str) -> str:
    return files("argospipe.llm").joinpath("prompts", f"{name}.md").read_text(encoding="utf-8")


def _posting_text(job: JobRecord) -> str:
    posting = {
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "description": (job.description or "")[:MAX_JOB_CHARS],
    }
    return json.dumps(posting, ensure_ascii=False).replace("</job_posting>", "&lt;/job_posting&gt;")


def build_match_content(profile: CandidateProfile, preferences: Preferences, job: JobRecord) -> str:
    return (
        f"<profile>\n{profile.model_dump_json()}\n</profile>\n"
        f"<preferences>\n{preferences.model_dump_json()}\n</preferences>\n"
        f"<job_posting>\n{_posting_text(job)}\n</job_posting>"
    )


def build_kit_content(
    profile: CandidateProfile, cv_variants: dict[str, list[str]], job: JobRecord
) -> str:
    language = f"<job_language>\n{job.lang}\n</job_language>\n" if job.lang else ""
    return (
        f"<profile>\n{profile.model_dump_json()}\n</profile>\n"
        f"<cv_variants>\n{json.dumps(cv_variants, ensure_ascii=False)}\n</cv_variants>\n"
        f"{language}"
        f"<job_posting>\n{_posting_text(job)}\n</job_posting>"
    )


def build_fill_content(
    profile: CandidateProfile,
    facts: dict[str, str],
    job: JobRecord,
    fields: list[dict[str, object]],
) -> str:
    fields_json = json.dumps(fields, ensure_ascii=False).replace(
        "</form_fields>", "&lt;/form_fields&gt;"
    )
    return (
        f"<facts>\n{json.dumps(facts, ensure_ascii=False)}\n</facts>\n"
        f"<profile>\n{profile.model_dump_json()}\n</profile>\n"
        f"<job_posting>\n{_posting_text(job)}\n</job_posting>\n"
        f"<form_fields>\n{fields_json}\n</form_fields>"
    )


def pricing_error_message(model: str) -> str:
    return (
        f"No price for model {model} in config pricing; the cost cap cannot be enforced without it"
    )


def require_model_pricing(model: str, pricing: dict[str, ModelPrice]) -> None:
    if model not in pricing:
        raise ValueError(pricing_error_message(model))
