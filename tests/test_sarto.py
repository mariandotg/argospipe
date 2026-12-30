import json
from pathlib import Path
from shutil import copyfile

import pytest

from argospipe.config import (
    Config,
    Profile,
    kit_version,
    load_config,
    load_profile,
    profile_version,
)
from argospipe.sarto import resolve_cvs

FIXTURE = Path(__file__).parent / "fixtures/sarto/gallery/manifest.json"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGOSPIPE_HOME", str(tmp_path))


@pytest.fixture
def manifest_path(tmp_path: Path) -> Path:
    path = tmp_path / "sarto/gallery/manifest.json"
    path.parent.mkdir(parents=True)
    copyfile(FIXTURE, path)
    return path


def without_untagged(warnings: list[str]) -> list[str]:
    """Drop the warning that the fixture's role without a variant always produces."""
    (untagged,) = [warning for warning in warnings if "'untagged'" in warning]
    return [warning for warning in warnings if warning != untagged]


def test_resolve_merges_role_cvs_without_mutating_profile(
    tmp_path: Path, manifest_path: Path
) -> None:
    path = tmp_path / "profile.yaml"
    path.write_text(
        "cv_variants:\n  backend: [Java]\n  platform: [Linux]\n  frontend: [CSS]\n"
        "cv_files:\n  backend: {en: old-backend.pdf}\n  frontend: frontend.pdf\n",
        encoding="utf-8",
    )
    (tmp_path / "config.yaml").write_text(
        f"sarto_home: '{manifest_path.parent.parent}'\n", encoding="utf-8"
    )
    original = path.read_bytes()
    profile = load_profile()

    resolved, warnings = resolve_cvs(profile, load_config())

    assert without_untagged(warnings) == []
    assert resolved is not profile
    assert resolved.cv_variants == {
        "backend": ["Python", "PostgreSQL"],
        "platform": ["Linux"],
        "frontend": ["CSS"],
    }
    gallery = manifest_path.parent
    assert resolved.cv_files == {
        "backend": {"es": gallery / "backend/es.pdf"},
        "platform": {"es": gallery / "platform/es.pdf", "en": gallery / "platform/en.pdf"},
        "frontend": Path("frontend.pdf"),
    }
    assert resolved.cv_path("backend", "en") == gallery / "backend/es.pdf"
    assert not (gallery / "backend/es.pdf").exists()
    assert profile.cv_variants["backend"] == ["Java"]
    assert profile.cv_files["backend"] == {"en": Path("old-backend.pdf")}
    assert path.read_bytes() == original


def test_unset_sarto_home_ignores_environment(
    manifest_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SARTO_HOME", str(manifest_path.parent.parent))
    profile = Profile(cv_variants={"manual": ["CSS"]})

    assert Config().sarto_home is None
    resolved, warnings = resolve_cvs(profile, Config())

    assert resolved is profile
    assert warnings == []


@pytest.mark.parametrize(
    "contents",
    [
        None,
        b"{",
        b"\xff",
        b'{"version": 1, "entries": [], "extra": NaN}',
        b'{"version": 2, "entries": []}',
        b'{"version": true, "entries": []}',
        b'{"version": "1", "entries": []}',
        b'{"version": 1, "entries": {}}',
        b'{"version": 1, "entries": [{"kind": "offer"}]}',
    ],
)
def test_invalid_or_missing_manifest_keeps_profile(
    manifest_path: Path, contents: bytes | None
) -> None:
    if contents is None:
        manifest_path.unlink()
    else:
        manifest_path.write_bytes(contents)
    profile = Profile(cv_variants={"manual": ["CSS"]})

    resolved, warnings = resolve_cvs(profile, Config(sarto_home=manifest_path.parent.parent))

    assert resolved is profile
    (warning,) = warnings
    assert str(manifest_path) in warning


def test_relative_home_is_rejected(
    manifest_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    profile = Profile()

    resolved, warnings = resolve_cvs(profile, Config(sarto_home=Path("sarto")))

    assert resolved is profile
    (warning,) = warnings
    assert "sarto_home" in warning
    assert str(manifest_path.relative_to(tmp_path)) in warning


def test_home_with_tilde_expands(
    manifest_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    resolved, warnings = resolve_cvs(Profile(), Config(sarto_home=Path("~/sarto")))

    assert without_untagged(warnings) == []
    assert resolved.cv_path("backend", "es") == manifest_path.parent / "backend/es.pdf"


@pytest.mark.parametrize(
    "pdf",
    [
        None,
        "/outside.pdf",
        "../outside.pdf",
        "backend/../other.pdf",
        "backend\\cv.pdf",
        "C:/cv.pdf",
    ],
)
def test_skips_invalid_pdf_but_keeps_other_language(manifest_path: Path, pdf: str | None) -> None:
    manifest = json.loads(manifest_path.read_bytes())
    manifest["entries"][2]["cvs"][1]["pdf"] = pdf
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    resolved, warnings = resolve_cvs(Profile(), Config(sarto_home=manifest_path.parent.parent))

    assert resolved.cv_files["platform"] == {"es": manifest_path.parent / "platform/es.pdf"}
    (warning,) = without_untagged(warnings)
    assert str(manifest_path) in warning
    assert "platform" in warning
    assert "en" in warning


def test_pdf_symlink_cannot_escape_gallery(manifest_path: Path, tmp_path: Path) -> None:
    gallery = manifest_path.parent
    (gallery / "backend").symlink_to(tmp_path, target_is_directory=True)
    profile = Profile(cv_files={"backend": Path("old-backend.pdf")})

    resolved, warnings = resolve_cvs(profile, Config(sarto_home=gallery.parent))

    assert resolved.cv_files["backend"] == {}
    assert resolved.cv_path("backend", "es") is None
    (warning,) = without_untagged(warnings)
    assert "backend/es.pdf" in warning


def test_duplicate_roles_keep_first_slug(manifest_path: Path) -> None:
    manifest = json.loads(manifest_path.read_bytes())
    duplicate = {
        **manifest["entries"][1],
        "slug": "z-backend",
        "stack": ["Ruby"],
        "cvs": [{"lang": "en", "yaml": "duplicate.yaml", "pdf": "duplicate.pdf"}],
    }
    manifest["entries"].insert(0, duplicate)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    resolved, warnings = resolve_cvs(Profile(), Config(sarto_home=manifest_path.parent.parent))

    assert resolved.cv_variants["backend"] == ["Python", "PostgreSQL"]
    assert resolved.cv_files["backend"] == {"es": manifest_path.parent / "backend/es.pdf"}
    (warning,) = without_untagged(warnings)
    assert str(manifest_path) in warning
    assert "z-backend" in warning


def test_empty_manifest_keeps_profile_without_warnings(manifest_path: Path) -> None:
    manifest_path.write_text('{"version": 1, "entries": []}', encoding="utf-8")
    profile = Profile(cv_variants={"manual": ["CSS"]})

    resolved, warnings = resolve_cvs(profile, Config(sarto_home=manifest_path.parent.parent))

    assert resolved == profile
    assert warnings == []


def test_extra_manifest_fields_are_ignored(manifest_path: Path) -> None:
    manifest = json.loads(manifest_path.read_bytes())
    manifest["extra"] = {"nested": True}
    manifest["entries"][1]["extra"] = True
    manifest["entries"][1]["cvs"][0]["extra"] = True
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    resolved, warnings = resolve_cvs(Profile(), Config(sarto_home=manifest_path.parent.parent))

    assert resolved.cv_variants["backend"] == ["Python", "PostgreSQL"]
    assert without_untagged(warnings) == []


def test_kit_version_changes_when_manifest_stack_changes(manifest_path: Path) -> None:
    profile = Profile()
    version = profile_version(profile)
    config = Config(sarto_home=manifest_path.parent.parent)
    before, _ = resolve_cvs(profile, config)
    manifest = json.loads(manifest_path.read_bytes())
    manifest["entries"][1]["stack"] = ["Go"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    after, _ = resolve_cvs(profile, config)

    assert kit_version(version, before.cv_variants) != kit_version(version, after.cv_variants)


@pytest.mark.parametrize("cvs", [[], [{"lang": "es", "yaml": "backend/es.yaml", "pdf": None}]])
def test_role_without_pdf_keeps_profile_cv(
    manifest_path: Path, cvs: list[dict[str, str | None]]
) -> None:
    manifest = json.loads(manifest_path.read_bytes())
    manifest["entries"][1]["cvs"] = cvs
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    profile = Profile(cv_files={"backend": Path("manual.pdf")})

    resolved, warnings = resolve_cvs(profile, Config(sarto_home=manifest_path.parent.parent))

    assert resolved.cv_files["backend"] == Path("manual.pdf")
    assert any("no PDF for variant 'backend'" in warning for warning in warnings)


def test_role_without_variant_warns_with_its_folder(manifest_path: Path) -> None:
    _, warnings = resolve_cvs(Profile(), Config(sarto_home=manifest_path.parent.parent))

    (warning,) = warnings
    assert str(manifest_path) in warning
    assert "'untagged'" in warning
    assert "no variant" in warning
