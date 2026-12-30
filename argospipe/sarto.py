import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, Field

from argospipe.config import Config, Profile


class ManifestCV(BaseModel):
    lang: Literal["es", "en"]
    yaml: str
    pdf: str | None


class ManifestEntry(BaseModel):
    slug: str
    kind: Literal["role", "offer"]
    title: str
    company: str | None
    url: str | None
    stack: list[str]
    variant: str | None
    cvs: list[ManifestCV]


class Manifest(BaseModel):
    version: int = Field(strict=True)
    entries: list[ManifestEntry]


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _gallery_pdf(gallery: Path, pdf: str) -> Path | None:
    relative = PurePosixPath(pdf)
    if (
        not relative.parts
        or relative.is_absolute()
        or ".." in relative.parts
        or "\\" in pdf
        or PureWindowsPath(pdf).drive
    ):
        return None
    path = gallery / relative
    try:
        if path.resolve().is_relative_to(gallery.resolve()):
            return path
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def resolve_cvs(profile: Profile, config: Config) -> tuple[Profile, list[str]]:
    if config.sarto_home is None:
        return profile, []

    try:
        gallery = config.sarto_home.expanduser() / "gallery"
    except RuntimeError:
        return profile, [f"Could not expand sarto_home: {config.sarto_home}"]
    manifest_path = gallery / "manifest.json"
    if not gallery.is_absolute():
        return profile, [f"sarto_home must be absolute to read {manifest_path}"]
    try:
        contents = manifest_path.read_bytes()
    except (OSError, ValueError):
        return profile, [f"Could not read sarto manifest: {manifest_path}"]
    try:
        manifest = Manifest.model_validate(
            json.loads(contents, parse_constant=_reject_json_constant)
        )
    except (ValueError, RecursionError):
        return profile, [f"Invalid sarto manifest: {manifest_path}"]
    if manifest.version != 1:
        return profile, [f"Unsupported sarto manifest version {manifest.version}: {manifest_path}"]

    resolved = profile.model_copy(deep=True)
    warnings: list[str] = []
    seen: set[str] = set()
    for entry in sorted(manifest.entries, key=lambda entry: entry.slug):
        variant = entry.variant
        if entry.kind != "role":
            continue
        if variant is None:
            warnings.append(f"{manifest_path}: skipping {entry.slug!r}, no variant")
            continue
        if variant in seen:
            warnings.append(
                f"{manifest_path}: skipping {entry.slug!r}, duplicate variant {variant!r}"
            )
            continue
        seen.add(variant)
        if entry.stack or variant not in resolved.cv_variants:
            resolved.cv_variants[variant] = entry.stack
        files: dict[str, Path] = {}
        for cv in entry.cvs:
            path = _gallery_pdf(gallery, cv.pdf) if cv.pdf is not None else None
            if path is None:
                reason = "no PDF" if cv.pdf is None else f"unsafe PDF path {cv.pdf!r}"
                warnings.append(f"{manifest_path}: skipping {entry.slug!r} ({cv.lang}), {reason}")
                continue
            files.setdefault(cv.lang, path)
        if all(cv.pdf is None for cv in entry.cvs):
            warnings.append(
                f"{manifest_path}: {entry.slug!r} has no PDF for variant {variant!r}, "
                "keeping profile.yaml"
            )
            continue
        resolved.cv_files[variant] = files

    return resolved, warnings
