import codecs
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path

from pypdf import PdfReader

from argospipe.config import CandidateProfile, Profile, save_profile
from argospipe.llm.provider import LLMProvider, Usage
from argospipe.llm.schemas import Position

_DATE = re.compile(r"^(\d{4})(?:-(\d{2}))?$")
NO_DATES_WARNING = (
    "The CV has no position dates: years of experience uses the number stated in the CV. "
    "Check it in profile.yaml."
)


def _month_index(value: str) -> int | None:
    match = _DATE.match(value.strip())
    if match is None:
        return None
    month = int(match[2] or 1)
    if not 1 <= month <= 12:
        return None
    return int(match[1]) * 12 + month - 1


def years_from_positions(positions: list[Position], today: date) -> tuple[int | None, list[str]]:
    current = today.year * 12 + today.month - 1
    spans: list[tuple[int, int]] = []
    skipped: list[str] = []
    for position in positions:
        start = _month_index(position.start)
        end = current if position.end is None else _month_index(position.end)
        if start is None or end is None or end < start:
            skipped.append(position.title)
            continue
        exclusive_end = current if position.end is None else min(end + 1, current)
        if exclusive_end > start:
            spans.append((start, exclusive_end))
    if not spans:
        return None, skipped
    months = 0
    merged_start, merged_end = sorted(spans)[0]
    for start, end in sorted(spans)[1:]:
        if start > merged_end:
            months += merged_end - merged_start
            merged_start, merged_end = start, end
        else:
            merged_end = max(merged_end, end)
    months += merged_end - merged_start
    return months // 12, skipped


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _cp1252_byte(exc: UnicodeError) -> tuple[str, int]:
    assert isinstance(exc, UnicodeDecodeError)
    return exc.object[exc.start : exc.end].decode("cp1252"), exc.end


codecs.register_error("argospipe-cp1252", _cp1252_byte)


def _decode_bytes(raw: bytes) -> str:
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    if raw.startswith(codecs.BOM_UTF8):
        return raw.removeprefix(codecs.BOM_UTF8).decode("utf-8", errors="argospipe-cp1252")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def _decode_text_cv(path: Path) -> str:
    try:
        text = _decode_bytes(path.read_bytes())
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"Could not decode CV {path}: not UTF-8, UTF-16 with BOM or Windows-1252 ({exc.reason})"
        ) from exc
    if "\x00" in text:
        raise ValueError(
            f"Could not decode CV {path}: it has null characters. Save it as UTF-8 and try again."
        )
    return _normalize_newlines(text)


def read_cv_text(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        text = "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    else:
        text = _decode_text_cv(path)
    if not text.strip():
        raise ValueError(f"No text found in CV: {path}")
    return text


async def import_profile(
    cv_path: Path,
    provider: LLMProvider,
    out_path: Path,
    force: bool,
    on_usage: Callable[[Usage], None] | None = None,
    today: date | None = None,
    on_warning: Callable[[str], None] | None = None,
) -> Profile:
    if out_path.exists() and not force:
        raise FileExistsError(f"Profile already exists: {out_path}. Use --force to overwrite it.")
    cv_text = read_cv_text(cv_path)
    extraction, usage = await provider.extract_profile(cv_text)
    candidate = CandidateProfile.model_validate(extraction.model_dump(exclude={"positions"}))
    years, skipped = years_from_positions(extraction.positions, today or date.today())
    if years is not None:
        candidate.years_experience = years
        if skipped and on_warning is not None:
            on_warning(
                f"Positions without valid dates were left out: {', '.join(skipped)}. "
                "Years of experience may be too low. Check it in profile.yaml."
            )
    elif on_warning is not None:
        if skipped:
            fallback = (
                "uses the number stated in the CV"
                if candidate.years_experience is not None
                else "is unknown"
            )
            on_warning(
                f"Positions without valid dates: {', '.join(skipped)}. "
                f"Years of experience {fallback}. Check it in profile.yaml."
            )
        elif candidate.years_experience is not None:
            on_warning(NO_DATES_WARNING)
    profile = Profile(profile=candidate)
    if out_path.exists() and not force:
        raise FileExistsError(f"Profile already exists: {out_path}. Use --force to overwrite it.")
    save_profile(profile, out_path)
    if on_usage is not None:
        on_usage(usage)
    return profile
