import re
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from argospipe.cli import app

SKILLS = Path(__file__).resolve().parent.parent / "skills"
COMMAND = re.compile(
    r"(?:`|^[ \t]*(?:\$ )?)argospipe((?:[ \t]+\w[\w.-]*(?=[ \t`]|$))+)",
    re.MULTILINE,
)
HOME_PATH = re.compile(r"(?<![\w./~-])/(?:Users|home)/")
BARE_SARTO = re.compile(r"(?<![\w./-])sarto[ \t]+(?:new|check|build|gallery)\b")


@pytest.fixture
def skill_files() -> list[Path]:
    folders = sorted(path for path in SKILLS.glob("*") if path.is_dir())
    assert {"argospipe", "job-search"} <= {folder.name for folder in folders}
    return [folder / "SKILL.md" for folder in folders]


def test_skills_have_matching_front_matter(skill_files: list[Path]) -> None:
    for skill in skill_files:
        lines = skill.read_text(encoding="utf-8").splitlines()
        assert lines and lines[0] == "---" and "---" in lines[1:], skill
        metadata = yaml.safe_load("\n".join(lines[1 : lines.index("---", 1)]))
        assert isinstance(metadata, dict) and metadata.get("name") == skill.parent.name, skill


def test_skill_commands_have_cli_help(skill_files: list[Path], tmp_path: Path) -> None:
    runner = CliRunner()
    for skill in skill_files:
        for command in COMMAND.findall(skill.read_text(encoding="utf-8")):
            result = runner.invoke(
                app, [*command.split(), "--help"], env={"ARGOSPIPE_HOME": str(tmp_path)}
            )
            assert result.exit_code == 0, f"{skill}: argospipe{command}\n{result.output}"


def test_skills_avoid_absolute_home_paths(skill_files: list[Path]) -> None:
    for skill in skill_files:
        assert HOME_PATH.search(skill.read_text(encoding="utf-8")) is None, skill


def test_skills_call_sarto_by_path(skill_files: list[Path]) -> None:
    for skill in skill_files:
        match = BARE_SARTO.search(skill.read_text(encoding="utf-8"))
        assert match is None, f"{skill}: bare sarto call {match and match.group(0)!r}"
