import asyncio
import json
import re
from datetime import date
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from typer.testing import CliRunner

from argospipe import cli
from argospipe.config import Config, ModelPrice, Preferences, load_profile, save_config
from argospipe.llm.provider import Usage
from argospipe.llm.schemas import Position, ProfileExtraction
from argospipe.profile_import import import_profile, read_cv_text, years_from_positions

FIXTURES = Path(__file__).parent / "fixtures" / "profile"

runner = CliRunner()


DEFAULT_EXTRACTION = ProfileExtraction(
    roles=["Tech Lead"],
    seniority="lead",
    years_experience=10,
    stack=["Python"],
    languages=["English"],
    highlights=["Built APIs"],
)


class FakeProvider:
    def __init__(self, extraction: ProfileExtraction = DEFAULT_EXTRACTION) -> None:
        self.calls: list[str] = []
        self.extraction = extraction

    async def extract_profile(self, cv_text: str) -> tuple[ProfileExtraction, Usage]:
        self.calls.append(cv_text)
        return self.extraction, Usage(tokens_in=100, tokens_out=20)


def _text_cv(tmp_path: Path) -> Path:
    path = tmp_path / "cv.txt"
    path.write_text("Tech Lead with 10 years of Python experience", encoding="utf-8")
    return path


def test_import_text_cv_writes_loadable_profile(tmp_path: Path) -> None:
    cv = _text_cv(tmp_path)
    out = tmp_path / "profile.yaml"
    provider = FakeProvider()

    profile = asyncio.run(import_profile(cv, provider, out, False))  # type: ignore[arg-type]

    assert provider.calls == [cv.read_text(encoding="utf-8")]
    assert load_profile(out) == profile
    assert profile.profile.roles == ["Tech Lead"]
    assert profile.preferences == Preferences()
    assert "preferences:" in out.read_text(encoding="utf-8")


def test_read_pdf_cv(tmp_path: Path) -> None:
    path = tmp_path / "cv.pdf"
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 20 200 Td (Python engineer) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    with path.open("wb") as stream:
        writer.write(stream)

    assert "Python engineer" in read_cv_text(path)


def test_empty_cv_has_clear_error(tmp_path: Path) -> None:
    path = tmp_path / "cv.txt"
    path.write_text("  \n", encoding="utf-8")
    with pytest.raises(ValueError, match="No text found in CV"):
        read_cv_text(path)


def test_read_windows_1252_cv(tmp_path: Path) -> None:
    path = tmp_path / "cv.txt"
    path.write_bytes("Diseño, 5 años".encode("cp1252"))

    assert read_cv_text(path) == "Diseño, 5 años"


def test_read_utf8_cv_is_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "cv.txt"
    path.write_text("Diseño, 5 años", encoding="utf-8")

    assert read_cv_text(path) == "Diseño, 5 años"


def test_read_utf8_cv_normalizes_crlf_like_before(tmp_path: Path) -> None:
    path = tmp_path / "cv.txt"
    path.write_bytes("Diseño\r\n5 años\r\n".encode())

    assert read_cv_text(path) == "Diseño\n5 años\n"


def test_read_windows_1252_cv_normalizes_crlf(tmp_path: Path) -> None:
    path = tmp_path / "cv.txt"
    path.write_bytes("Diseño\r\n5 años\r\n".encode("cp1252"))

    assert read_cv_text(path) == "Diseño\n5 años\n"


def test_read_utf8_cv_strips_bom(tmp_path: Path) -> None:
    path = tmp_path / "cv.txt"
    path.write_bytes(b"\xef\xbb\xbfPython engineer")

    assert read_cv_text(path) == "Python engineer"


def test_read_cv_neither_utf8_nor_cp1252_names_file_and_encodings(tmp_path: Path) -> None:
    path = tmp_path / "cv.txt"
    path.write_bytes(b"Python \x81 engineer")

    with pytest.raises(ValueError, match=r"cv\.txt.*UTF-8.*Windows-1252"):
        read_cv_text(path)


def test_cli_cv_neither_utf8_nor_cp1252_exits_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARGOSPIPE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    cv = tmp_path / "cv.txt"
    cv.write_bytes(b"Python \x81 engineer")

    result = runner.invoke(cli.app, ["profile", "import", str(cv)])

    assert result.exit_code == 1
    assert "cv.txt" in result.output
    assert "UTF-8" in result.output
    assert "Windows-1252" in result.output
    assert "Traceback" not in result.output


def test_import_refuses_overwrite_before_provider_call(tmp_path: Path) -> None:
    cv = _text_cv(tmp_path)
    out = tmp_path / "profile.yaml"
    out.write_text("existing content", encoding="utf-8")
    provider = FakeProvider()

    with pytest.raises(FileExistsError, match="--force"):
        asyncio.run(import_profile(cv, provider, out, False))  # type: ignore[arg-type]

    assert provider.calls == []
    assert out.read_text(encoding="utf-8") == "existing content"


def test_cli_import_and_force(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGOSPIPE_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("OPENAI_API_KEY", "secret-test-key")
    save_config(
        Config(
            model="configured-model",
            pricing={"configured-model": ModelPrice(input_per_mtok=1.0, output_per_mtok=5.0)},
        )
    )
    cv = _text_cv(tmp_path)
    provider = FakeProvider()
    models: list[str] = []

    def fake_make_provider(config: Config) -> FakeProvider:
        models.append(config.model)
        return provider

    monkeypatch.setattr(cli, "make_provider", fake_make_provider)
    first = runner.invoke(cli.app, ["profile", "import", str(cv)])
    output = re.sub(r"\x1b\[[0-9;]*m", "", first.output)
    assert first.exit_code == 0, first.output
    assert "profile.yaml" in output
    assert "Tech Lead" in output
    assert "100 input" in output
    assert "20 output" in output
    assert "$0.000200" in output
    assert "preferences" in output
    assert "secret-test-key" not in output
    assert models == ["configured-model"]
    assert load_profile().profile.roles == ["Tech Lead"]

    refused = runner.invoke(cli.app, ["profile", "import", str(cv)])
    assert refused.exit_code == 1
    assert "--force" in refused.output
    assert len(provider.calls) == 1

    forced = runner.invoke(cli.app, ["profile", "import", str(cv), "--force", "--model", "other"])
    assert forced.exit_code == 0, forced.output
    assert models == ["configured-model", "other"]
    assert len(provider.calls) == 2


def test_cli_missing_key_exits_without_provider_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARGOSPIPE_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(cli, "get_api_key", lambda *_: None)
    cv = _text_cv(tmp_path)
    provider = FakeProvider()
    monkeypatch.setattr(cli, "make_provider", lambda config: provider)

    result = runner.invoke(cli.app, ["profile", "import", str(cv)])

    assert result.exit_code == 1
    assert "API key" in result.output
    assert provider.calls == []
    assert not (tmp_path / "data" / "profile.yaml").exists()


def test_cli_corrupt_pdf_exits_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGOSPIPE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.7 not really a pdf")

    result = runner.invoke(cli.app, ["profile", "import", str(cv)])

    assert result.exit_code == 1
    assert "Profile import failed" in result.output
    assert not (tmp_path / "home" / "profile.yaml").exists()


def test_years_from_dated_positions_merge_overlap_and_ignore_explicit_number(
    tmp_path: Path,
) -> None:
    extraction = ProfileExtraction.model_validate(
        json.loads((FIXTURES / "cv_overlap.json").read_text(encoding="utf-8"))
    )
    provider = FakeProvider(extraction)
    warnings: list[str] = []

    profile = asyncio.run(
        import_profile(
            FIXTURES / "cv_overlap.txt",
            provider,  # type: ignore[arg-type]
            tmp_path / "profile.yaml",
            False,
            today=date(2026, 12, 9),
            on_warning=warnings.append,
        )
    )

    # 2014-03..2020-05 (75 months, overlap counted once) + 2021-01..2026-11 (71 months)
    assert profile.profile.years_experience == 12
    assert warnings == []
    assert "positions" not in (tmp_path / "profile.yaml").read_text(encoding="utf-8")


def test_years_from_positions_floors_partial_years() -> None:
    positions = [Position(title="Dev", start="2020-01", end="2021-11")]
    assert years_from_positions(positions, date(2026, 1, 1)) == (1, [])


def test_closed_job_counts_end_month() -> None:
    positions = [Position(title="Dev", start="2026-01", end="2026-12")]
    assert years_from_positions(positions, date(2027, 1, 1)) == (1, [])


def test_closed_job_ending_in_future_is_clamped_to_today() -> None:
    positions = [Position(title="Dev", start="2020-01", end="2027-12")]
    # clamped to 2020-01..2026-11 (83 months), not 2020-01..2027-12 (96 months)
    assert years_from_positions(positions, date(2026, 12, 9)) == (6, [])
    same_month = [Position(title="Dev", start="2026-01", end="2026-12")]
    assert years_from_positions(same_month, date(2026, 12, 9)) == (0, [])
    with_future = [
        Position(title="Dev", start="2020-12", end=None),
        Position(title="Next", start="2027-03", end="2028-03"),
    ]
    assert years_from_positions(with_future, date(2026, 12, 9)) == (6, [])


def test_current_job_excludes_incomplete_current_month() -> None:
    positions = [Position(title="Dev", start="2026-01", end=None)]
    assert years_from_positions(positions, date(2026, 12, 9)) == (0, [])
    assert years_from_positions(positions, date(2027, 1, 1)) == (1, [])


def test_years_from_positions_without_dates_is_none() -> None:
    positions = [Position(title="Dev", start="", end=None)]
    assert years_from_positions(positions, date(2026, 1, 1)) == (None, ["Dev"])


def test_year_only_dates_count_from_january() -> None:
    positions = [Position(title="Dev", start="2014", end="2018")]
    assert years_from_positions(positions, date(2026, 12, 9)) == (4, [])


def test_year_only_and_month_dates_overlap_merge() -> None:
    positions = [
        Position(title="Dev", start="2014", end="2018"),
        Position(title="Lead", start="2017-06", end="2020-05"),
    ]
    # 2014-01..2020-05 is 77 months; summing without merge would give 85 (7 years)
    assert years_from_positions(positions, date(2026, 12, 9)) == (6, [])


def _import_with_warnings(
    tmp_path: Path, extraction: ProfileExtraction
) -> tuple[int | None, list[str]]:
    warnings: list[str] = []
    profile = asyncio.run(
        import_profile(
            _text_cv(tmp_path),
            FakeProvider(extraction),  # type: ignore[arg-type]
            tmp_path / "profile.yaml",
            False,
            today=date(2026, 12, 9),
            on_warning=warnings.append,
        )
    )
    return profile.profile.years_experience, warnings


def test_all_positions_invalid_names_them_and_uses_stated_number(tmp_path: Path) -> None:
    positions = [Position(title="Backend Engineer", start="circa 2014", end=None)]
    years, warnings = _import_with_warnings(
        tmp_path, DEFAULT_EXTRACTION.model_copy(update={"positions": positions})
    )
    assert years == 10
    assert len(warnings) == 1
    assert "Backend Engineer" in warnings[0]
    assert "stated in the CV" in warnings[0]


def test_all_positions_invalid_without_stated_number_still_warns(tmp_path: Path) -> None:
    positions = [Position(title="Backend Engineer", start="", end=None)]
    years, warnings = _import_with_warnings(
        tmp_path,
        DEFAULT_EXTRACTION.model_copy(update={"positions": positions, "years_experience": None}),
    )
    assert years is None
    assert len(warnings) == 1
    assert "Backend Engineer" in warnings[0]
    assert "unknown" in warnings[0]


def test_undated_position_is_skipped_with_warning(tmp_path: Path) -> None:
    positions = [
        Position(title="Backend Engineer", start="2014-13", end="2018-02"),
        Position(title="Senior Engineer", start="2020-01", end="2023-12"),
    ]
    provider = FakeProvider(DEFAULT_EXTRACTION.model_copy(update={"positions": positions}))
    warnings: list[str] = []

    profile = asyncio.run(
        import_profile(
            _text_cv(tmp_path),
            provider,  # type: ignore[arg-type]
            tmp_path / "profile.yaml",
            False,
            today=date(2026, 12, 9),
            on_warning=warnings.append,
        )
    )

    assert profile.profile.years_experience == 4
    assert len(warnings) == 1
    assert "Backend Engineer" in warnings[0]
    assert "too low" in warnings[0]


def test_cv_without_dates_uses_explicit_number_and_warns(tmp_path: Path) -> None:
    provider = FakeProvider(DEFAULT_EXTRACTION.model_copy(update={"positions": []}))
    warnings: list[str] = []

    profile = asyncio.run(
        import_profile(
            _text_cv(tmp_path),
            provider,  # type: ignore[arg-type]
            tmp_path / "profile.yaml",
            False,
            on_warning=warnings.append,
        )
    )

    assert profile.profile.years_experience == 10
    assert len(warnings) == 1
    assert "dates" in warnings[0]


def test_cli_prints_warning_when_cv_has_no_dates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARGOSPIPE_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(cli, "make_provider", lambda config: FakeProvider())

    result = runner.invoke(cli.app, ["profile", "import", str(_text_cv(tmp_path))])

    assert result.exit_code == 0, result.output
    assert "no position dates" in result.output


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_read_utf16_cv_with_bom(tmp_path: Path, encoding: str) -> None:
    path = tmp_path / "cv.txt"
    path.write_bytes("\ufeffJosé \u2013 5 años\r\nPython".encode(encoding))

    assert read_cv_text(path) == "José \u2013 5 años\nPython"


def test_read_utf8_bom_cv_with_cp1252_byte(tmp_path: Path) -> None:
    path = tmp_path / "cv.txt"
    path.write_bytes(b"\xef\xbb\xbf" + "José ".encode() + "\u2013".encode("cp1252"))

    assert read_cv_text(path) == "José \u2013"


@pytest.mark.parametrize(
    "raw",
    [
        b"\xef\xbb\xbfPython \x81 engineer",
        b"\xff\xfeJ\x00o",
        "José".encode("utf-16-le"),
        "\ufeffJosé".encode("utf-32-le"),
    ],
    ids=["utf8-bom-bad-byte", "utf16-truncated", "utf16-without-bom", "utf32"],
)
def test_undecodable_cv_names_file(tmp_path: Path, raw: bytes) -> None:
    path = tmp_path / "cv.txt"
    path.write_bytes(raw)

    with pytest.raises(ValueError, match=r"Could not decode CV .*cv\.txt"):
        read_cv_text(path)
