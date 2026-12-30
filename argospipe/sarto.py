import json
import os
import tempfile
from contextlib import suppress
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, Field

from argospipe.config import Config, Profile, sarto_cache_path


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


class CachedManifest(BaseModel):
    """The last manifest that loaded, so a broken one does not change the kit key."""

    path: str
    manifest: Manifest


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


def _manifest_path(sarto_home: Path) -> Path | None:
    try:
        return sarto_home.expanduser() / "gallery" / "manifest.json"
    except RuntimeError:
        return None


def manifest_mtime(config: Config) -> int | None:
    if config.sarto_home is None:
        return None
    path = _manifest_path(config.sarto_home)
    if path is None:
        return None
    try:
        return path.stat().st_mtime_ns
    except (OSError, ValueError):
        return None


def _read_manifest(path: Path) -> Manifest | str:
    """Return the manifest, or the reason it cannot be used."""
    try:
        contents = path.read_bytes()
    except (OSError, ValueError):
        return f"Could not read sarto manifest: {path}"
    try:
        manifest = Manifest.model_validate(
            json.loads(contents, parse_constant=_reject_json_constant)
        )
    except (ValueError, RecursionError):
        return f"Invalid sarto manifest: {path}"
    if manifest.version != 1:
        return f"Unsupported sarto manifest version {manifest.version}: {path}"
    return manifest


def _cached_manifest(path: Path) -> Manifest | None:
    try:
        cached = CachedManifest.model_validate_json(sarto_cache_path().read_bytes())
    except (OSError, ValueError):
        return None
    return cached.manifest if cached.path == str(path) else None


def _cache_manifest(path: Path, manifest: Manifest) -> None:
    contents = CachedManifest(path=str(path), manifest=manifest).model_dump_json()
    target = sarto_cache_path()
    # The cache is a fallback: it never creates the data dir nor fails the command.
    with suppress(OSError):
        if target.is_file() and target.read_text(encoding="utf-8") == contents:
            return
        # `serve` and a CLI run can write at once; replace keeps the file whole.
        fd, temporary = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(contents)
        os.replace(temporary, target)


def resolve_cvs(profile: Profile, config: Config) -> tuple[Profile, list[str]]:
    if config.sarto_home is None:
        return profile, []

    manifest_path = _manifest_path(config.sarto_home)
    if manifest_path is None:
        return profile, [f"Could not expand sarto_home: {config.sarto_home}"]
    gallery = manifest_path.parent
    if not gallery.is_absolute():
        return profile, [f"sarto_home must be absolute to read {manifest_path}"]

    warnings: list[str] = []
    manifest = _read_manifest(manifest_path)
    if isinstance(manifest, str):
        cached = _cached_manifest(manifest_path)
        if cached is None:
            return profile, [manifest]
        warnings.append(f"{manifest}. Using the previous kits.")
        manifest = cached
    else:
        _cache_manifest(manifest_path, manifest)

    resolved = profile.model_copy(deep=True)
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
