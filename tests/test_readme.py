import re
from pathlib import Path

import yaml

from argospipe.config import Config, Profile

README = Path(__file__).resolve().parent.parent / "README.md"
BLOCK = re.compile(r"```yaml\n(# (config|profile)\.yaml\n.*?)```", re.DOTALL)


def _blocks(kind: str) -> list[str]:
    text = README.read_text(encoding="utf-8")
    return [m.group(1) for m in BLOCK.finditer(text) if m.group(2) == kind]


def _assert_loads(model: type[Config] | type[Profile], block: str) -> None:
    data = yaml.safe_load(block)
    loaded = model.model_validate(data)
    assert loaded.model_dump(mode="json", exclude_unset=True) == data


def test_readme_config_examples_load_with_the_real_model() -> None:
    blocks = _blocks("config")
    assert blocks
    for block in blocks:
        _assert_loads(Config, block)


def test_readme_profile_examples_load_with_the_real_model() -> None:
    blocks = _blocks("profile")
    assert blocks
    for block in blocks:
        _assert_loads(Profile, block)
