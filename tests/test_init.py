import asyncio
from collections.abc import Iterator
from pathlib import Path

import anthropic
import httpx2
import keyring
import keyring.backend
import keyring.errors
import openai
import pytest
from typer.testing import CliRunner

from argospipe import cli
from argospipe.config import (
    HOME_ENV,
    AtsSourceConfig,
    CandidateProfile,
    Config,
    FileSourceConfig,
    NotionSourceConfig,
    Preferences,
    Profile,
    load_config,
    load_profile,
    profile_path,
    save_config,
    save_profile,
)
from argospipe.core.models import JobRecord
from argospipe.core.schemas import ApplicationKit, MatchResult
from argospipe.credentials import (
    ENV_VAR,
    NOTION_KEYRING_USERNAME,
    PROVIDER_ENV,
    SERVICE_NAME,
    get_api_key,
    save_api_key,
)
from argospipe.init_wizard import InitWizardDeps, merge_company_sources
from argospipe.llm.provider import Usage
from argospipe.llm.schemas import ProfileExtraction
from argospipe.sources.companies import companies_as_sources

runner = CliRunner()


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self) -> None:
        self.passwords: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, password: str) -> None:
        self.passwords[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        return self.passwords.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        self.passwords.pop((service, username), None)


@pytest.fixture
def memory_keyring() -> Iterator[MemoryKeyring]:
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memory_keyring: MemoryKeyring) -> Path:
    memory_keyring.passwords.clear()
    data = tmp_path / "data"
    monkeypatch.setenv(HOME_ENV, str(data))
    for env_name in PROVIDER_ENV.values():
        monkeypatch.delenv(env_name, raising=False)
    return data


def _cv(tmp_path: Path) -> Path:
    path = tmp_path / "cv.txt"
    path.write_text("Senior backend engineer with Python experience", encoding="utf-8")
    return path


def _happy_input(
    cv: Path,
    *,
    api_key: str | None = "sk-good",
    run_now: str = "n",
    llm_provider: str = "",
) -> str:
    lines: list[str] = [llm_provider]
    if api_key is not None:
        lines.append(api_key)
    lines.extend(
        [
            str(cv),
            "n",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            run_now,
        ]
    )
    return "\n".join(lines)


async def _noop_validate(key: str, model: str, provider: str) -> None:
    return None


def _auth_error() -> anthropic.AuthenticationError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(401, request=request)
    return anthropic.AuthenticationError(
        "invalid key",
        response=response,
        body=None,
    )


def _connection_error() -> anthropic.APIConnectionError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.APIConnectionError(request=request)


def _openai_auth_error() -> openai.AuthenticationError:
    request = httpx2.Request("GET", "https://api.openai.com/v1/models/gpt-6-luna")
    response = httpx2.Response(401, request=request)
    return openai.AuthenticationError("invalid key", response=response, body=None)


def _openai_connection_error() -> openai.APIConnectionError:
    request = httpx2.Request("GET", "https://api.openai.com/v1/models/gpt-6-luna")
    return openai.APIConnectionError(request=request)


def _openai_model_not_found() -> openai.NotFoundError:
    request = httpx2.Request("GET", "https://api.openai.com/v1/models/gpt-6-luna")
    response = httpx2.Response(404, request=request)
    return openai.NotFoundError("model not found", response=response, body=None)


def _patch_init_deps(monkeypatch: pytest.MonkeyPatch, deps: InitWizardDeps) -> None:
    import argospipe.init_wizard as init_wizard

    def wrapped(force: bool = False) -> None:
        init_wizard.init_command(force=force, deps=deps)

    monkeypatch.setattr(cli, "init_command", wrapped)


class FakeProvider:
    def __init__(self, model: str) -> None:
        self.model = model

    async def extract_profile(self, cv_text: str) -> tuple[ProfileExtraction, Usage]:
        return (
            ProfileExtraction(
                roles=["Backend Engineer"],
                seniority="senior",
                years_experience=8,
                stack=["Python", "PostgreSQL"],
                languages=["English", "Spanish"],
                highlights=["Scaled APIs"],
            ),
            Usage(tokens_in=50, tokens_out=10),
        )

    async def match(
        self,
        profile: CandidateProfile,
        preferences: Preferences,
        job: JobRecord,
    ) -> tuple[MatchResult, Usage]:
        raise AssertionError("not used in init tests")

    async def kit(
        self, profile: CandidateProfile, cv_variants: dict[str, list[str]], job: JobRecord
    ) -> tuple[ApplicationKit, Usage]:
        raise NotImplementedError


class OrderTrackingProvider:
    def __init__(self, model: str) -> None:
        self.model = model
        self.events: list[str] = []

    async def extract_profile(self, cv_text: str) -> tuple[ProfileExtraction, Usage]:
        self.events.append("extract_profile")
        return (
            ProfileExtraction(
                roles=["Backend Engineer"],
                seniority="senior",
                years_experience=8,
                stack=["Python"],
                languages=["English"],
                highlights=[],
            ),
            Usage(tokens_in=1, tokens_out=1),
        )

    async def match(
        self,
        profile: CandidateProfile,
        preferences: Preferences,
        job: JobRecord,
    ) -> tuple[MatchResult, Usage]:
        raise AssertionError("not used in init tests")

    async def kit(
        self, profile: CandidateProfile, cv_variants: dict[str, list[str]], job: JobRecord
    ) -> tuple[ApplicationKit, Usage]:
        raise NotImplementedError


def test_get_api_key_prefers_env_over_keyring(
    monkeypatch: pytest.MonkeyPatch, memory_keyring: MemoryKeyring
) -> None:
    save_api_key("keyring-secret", "anthropic")
    monkeypatch.setenv(ENV_VAR, "env-secret")

    assert get_api_key("anthropic") == "env-secret"


def test_happy_path_writes_profile_config_and_keyring(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    run_calls: list[str] = []

    async def validate(key: str, model: str, provider: str) -> None:
        assert provider == "openai"
        assert model == "gpt-6-luna"
        if key != "sk-good":
            raise _openai_auth_error()

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: run_calls.append("run"),
    )
    _patch_init_deps(monkeypatch, deps)

    result = runner.invoke(cli.app, ["init"], input=_happy_input(cv))

    assert result.exit_code == 0, result.output
    profile = load_profile()
    assert profile.profile.roles == ["Backend Engineer"]
    assert profile.preferences.modalities == ["remote"]
    assert profile.preferences.threshold == 70

    config = load_config()
    latam_names = {s.name for s in companies_as_sources(["latam"])}
    configured = {
        (s.ats, s.slug) for s in config.sources if hasattr(s, "ats") and hasattr(s, "slug")
    }
    assert configured.issuperset({(s.ats, s.slug) for s in companies_as_sources(["latam"])})
    assert len(configured) == len(latam_names)

    assert keyring.get_password(SERVICE_NAME, "openai") == "sk-good"
    assert keyring.get_password(SERVICE_NAME, "anthropic") is None
    assert load_config().provider == "openai"
    assert load_config().model == "gpt-6-luna"
    assert "sk-good" not in result.output
    assert run_calls == []


def test_invalid_api_key_retried_then_succeeds(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    attempts: list[str] = []

    async def validate(key: str, model: str, provider: str) -> None:
        attempts.append(key)
        if key != "sk-good":
            raise _openai_auth_error()

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    input_lines = "\n".join(
        ["", "bad-1", "bad-2", "sk-good", str(cv), "n", "", "", "", "", "", "es", "", "n"]
    )
    result = runner.invoke(cli.app, ["init"], input=input_lines)

    assert result.exit_code == 0, result.output
    assert attempts == ["bad-1", "bad-2", "sk-good"]
    assert keyring.get_password(SERVICE_NAME, "openai") == "sk-good"


def test_api_key_max_attempts_exits_without_saving(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)

    async def validate(key: str, model: str, provider: str) -> None:
        raise _openai_auth_error()

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    input_lines = "\n".join(["", "bad-1", "bad-2", "bad-3", str(cv)])
    result = runner.invoke(cli.app, ["init"], input=input_lines)

    assert result.exit_code == 1, result.output
    assert "Invalid API key after 3 attempts" in result.output
    assert keyring.get_password(SERVICE_NAME, "openai") is None


def test_network_error_during_api_key_validation_exits_without_saving(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)

    async def validate(key: str, model: str, provider: str) -> None:
        raise _openai_connection_error()

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(cli.app, ["init"], input="\n".join(["", "sk-any", str(cv)]))

    assert result.exit_code == 1, result.output
    assert "Network error" in result.output
    assert "Invalid API key" not in result.output
    assert keyring.get_password(SERVICE_NAME, "openai") is None


def test_keyring_failure_sets_env_and_continues(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)

    def failing_save(key: str, provider: str = "openai") -> None:
        raise keyring.errors.KeyringError("no backend")

    monkeypatch.setattr("argospipe.init_wizard.save_api_key", failing_save)

    deps = InitWizardDeps(
        validate_api_key=_noop_validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(cli.app, ["init"], input=_happy_input(cv, api_key="sk-good"))

    assert result.exit_code == 0, result.output
    assert "could not store" in result.output.lower()
    assert "sk-good" not in result.output
    assert get_api_key("openai") == "sk-good"
    assert load_profile().profile.roles == ["Backend Engineer"]


def test_api_key_prompted_before_profile_extraction(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    provider_holder: list[OrderTrackingProvider] = []
    validation_happened = False

    def factory(config: Config) -> OrderTrackingProvider:
        provider = OrderTrackingProvider(config.model)
        provider_holder.append(provider)
        return provider

    async def validate(key: str, model: str, provider: str) -> None:
        nonlocal validation_happened
        validation_happened = True
        assert provider_holder == []

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=factory,
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(cli.app, ["init"], input=_happy_input(cv, api_key="sk-good"))

    assert result.exit_code == 0, result.output
    assert validation_happened
    assert provider_holder[0].events == ["extract_profile"]


def test_run_now_without_injected_run_command_avoids_nested_event_loop(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    executed: list[str] = []

    def fake_execute_run() -> None:
        asyncio.run(asyncio.sleep(0))
        executed.append("ran")

    monkeypatch.setattr(cli, "execute_run", fake_execute_run)

    deps = InitWizardDeps(
        validate_api_key=_noop_validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=None,
    )
    _patch_init_deps(monkeypatch, deps)

    result = runner.invoke(
        cli.app,
        ["init"],
        input=_happy_input(cv, api_key="sk-good", run_now="y"),
    )

    assert result.exit_code == 0, result.output
    assert executed == ["ran"]


def test_invalid_modality_reprompts_then_succeeds(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    deps = InitWizardDeps(
        validate_api_key=_noop_validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    lines = [
        "",
        "sk-good",
        str(cv),
        "n",
        "teleport",
        "remote",
        "",
        "",
        "",
        "",
        "",
        "",
        "n",
    ]
    result = runner.invoke(cli.app, ["init"], input="\n".join(lines))

    assert result.exit_code == 0, result.output
    assert "Unknown modalities" in result.output
    assert load_profile().preferences.modalities == ["remote"]


def test_init_skips_notion_when_user_declines(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    deps = InitWizardDeps(
        validate_api_key=_noop_validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(cli.app, ["init"], input=_happy_input(cv, api_key="sk-good"))

    assert result.exit_code == 0, result.output
    assert not any(isinstance(s, NotionSourceConfig) for s in load_config().sources)
    assert keyring.get_password(SERVICE_NAME, NOTION_KEYRING_USERNAME) is None


def test_init_adds_notion_source_when_confirmed(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    database_id = "6e93ce47f5bc47a0bdbdb5f135f0a980"
    lines = _happy_input(cv, api_key="sk-good").split("\n")
    lines[-2] = "y"
    lines.insert(-1, database_id)
    lines.insert(-1, "secret-notion-token")

    deps = InitWizardDeps(
        validate_api_key=_noop_validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(cli.app, ["init"], input="\n".join(lines))

    assert result.exit_code == 0, result.output
    notion_sources = [s for s in load_config().sources if isinstance(s, NotionSourceConfig)]
    assert len(notion_sources) == 1
    assert notion_sources[0].database_id == database_id
    assert keyring.get_password(SERVICE_NAME, NOTION_KEYRING_USERNAME) == "secret-notion-token"
    assert "secret-notion-token" not in result.output


def test_invalid_seniority_and_region_reprompt_then_succeed(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    deps = InitWizardDeps(
        validate_api_key=_noop_validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    lines = ["", "sk-good", str(cv), "n", "", "", "wizard", "senior", "", "", "mars", "es", "", "n"]
    result = runner.invoke(cli.app, ["init"], input="\n".join(lines))

    assert result.exit_code == 0, result.output
    assert "Unknown seniority" in result.output
    assert "Unknown regions" in result.output
    assert load_profile().preferences.min_seniority == "senior"


def test_invalid_threshold_three_times_exits(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    deps = InitWizardDeps(
        validate_api_key=_noop_validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    lines = [
        "",
        "sk-good",
        str(cv),
        "n",
        "",
        "",
        "",
        "",
        "abc",
        "200",
        "999",
        "",
        "n",
    ]
    result = runner.invoke(cli.app, ["init"], input="\n".join(lines))

    assert result.exit_code == 1, result.output
    assert "Threshold must be an integer" in result.output


def test_existing_profile_not_overwritten_without_confirmation(tmp_path: Path, home: Path) -> None:
    existing = Profile()
    existing.profile.roles = ["Keep Me"]
    save_profile(existing)
    original = profile_path().read_text(encoding="utf-8")

    result = runner.invoke(
        cli.app,
        ["init"],
        input="\n".join(["n"]),
    )

    assert result.exit_code == 0, result.output
    assert profile_path().read_text(encoding="utf-8") == original
    assert load_profile().profile.roles == ["Keep Me"]


def test_force_skips_overwrite_confirmation(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    save_profile(Profile())
    save_config(Config())

    deps = InitWizardDeps(
        provider_factory=lambda config: FakeProvider(config.model),
        validate_api_key=_noop_validate,
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)

    result = runner.invoke(
        cli.app,
        ["init", "--force"],
        input=_happy_input(cv, api_key="sk-good"),
    )

    assert result.exit_code == 0, result.output
    assert load_profile().profile.roles == ["Backend Engineer"]


def test_force_overwrites_existing_config_yaml(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    config = Config()
    config.model = "custom-model"
    save_config(config)

    deps = InitWizardDeps(
        provider_factory=lambda config: FakeProvider(config.model),
        validate_api_key=_noop_validate,
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)

    result = runner.invoke(
        cli.app,
        ["init", "--force"],
        input=_happy_input(cv, api_key="sk-good"),
    )

    assert result.exit_code == 0, result.output
    assert load_config().model == "custom-model"
    assert len(load_config().sources) > 0


def test_init_keeps_existing_sources_in_config(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    custom = FileSourceConfig(path=Path("/tmp/jobs.json"))
    config = Config(sources=[custom])
    save_config(config)

    deps = InitWizardDeps(
        provider_factory=lambda config: FakeProvider(config.model),
        validate_api_key=_noop_validate,
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)

    result = runner.invoke(
        cli.app,
        ["init", "--force"],
        input=_happy_input(cv, api_key="sk-good"),
    )

    assert result.exit_code == 0, result.output
    loaded = load_config()
    assert any(
        isinstance(s, FileSourceConfig) and s.path == Path("/tmp/jobs.json") for s in loaded.sources
    )
    assert any(isinstance(s, AtsSourceConfig) for s in loaded.sources)


def test_merge_company_sources_keeps_existing_and_avoids_duplicates() -> None:
    first = companies_as_sources(["latam"])[0]
    config = Config(sources=[first])
    merge_company_sources(config, ["latam", "es"])
    keys = [(s.ats, s.slug) for s in config.sources if isinstance(s, AtsSourceConfig)]
    assert len(keys) == len(set(keys))
    assert len(config.sources) > 1


def test_offers_run_when_confirmed(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    run_calls: list[str] = []

    deps = InitWizardDeps(
        provider_factory=lambda config: FakeProvider(config.model),
        validate_api_key=_noop_validate,
        run_command=lambda: run_calls.append("ran"),
    )
    _patch_init_deps(monkeypatch, deps)

    result = runner.invoke(
        cli.app,
        ["init"],
        input=_happy_input(cv, api_key="sk-good", run_now="y"),
    )

    assert result.exit_code == 0, result.output
    assert run_calls == ["ran"]


def test_init_reprompts_after_invalid_notion_id(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    database_id = "6e93ce47f5bc47a0bdbdb5f135f0a980"
    lines = _happy_input(cv, api_key="sk-good").split("\n")
    lines[-2] = "y"
    lines.insert(-1, "https://example.com/not-notion")
    lines.insert(-1, database_id)
    lines.insert(-1, "secret-notion-token")

    deps = InitWizardDeps(
        validate_api_key=_noop_validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(cli.app, ["init"], input="\n".join(lines))

    assert result.exit_code == 0, result.output
    assert "Invalid Notion database id" in result.output
    notion_sources = [s for s in load_config().sources if isinstance(s, NotionSourceConfig)]
    assert [s.database_id for s in notion_sources] == [database_id]


def test_init_anthropic_choice_sets_model_and_saves_anthropic_key(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)

    async def validate(key: str, model: str, provider: str) -> None:
        assert provider == "anthropic"
        assert model == "claude-haiku-4-5"
        if key != "sk-anthropic":
            raise _auth_error()

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(
        cli.app,
        ["init"],
        input=_happy_input(cv, api_key="sk-anthropic", llm_provider="anthropic"),
    )

    assert result.exit_code == 0, result.output
    assert load_config().provider == "anthropic"
    assert load_config().model == "claude-haiku-4-5"
    assert keyring.get_password(SERVICE_NAME, "anthropic") == "sk-anthropic"
    assert keyring.get_password(SERVICE_NAME, "openai") is None


def test_init_skips_api_key_prompt_when_provider_key_exists(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch, memory_keyring: MemoryKeyring
) -> None:
    cv = _cv(tmp_path)
    save_api_key("existing-openai", "openai")
    validated = False

    async def validate(key: str, model: str, provider: str) -> None:
        nonlocal validated
        validated = True

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(
        cli.app,
        ["init"],
        input=_happy_input(cv, api_key=None),
    )

    assert result.exit_code == 0, result.output
    assert validated is False
    assert "OpenAI API key" not in result.output
    assert keyring.get_password(SERVICE_NAME, "openai") == "existing-openai"


def test_model_not_found_exits_without_retry(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    calls: list[str] = []

    async def validate(key: str, model: str, provider: str) -> None:
        calls.append(key)
        raise _openai_model_not_found()

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(cli.app, ["init"], input="\n".join(["", "sk-any", str(cv)]))

    assert result.exit_code == 1, result.output
    assert "Model gpt-6-luna is not available" in result.output
    assert "Invalid API key" not in result.output
    assert calls == ["sk-any"]


def test_init_openai_choice_replaces_legacy_claude_model(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_config(Config(provider="anthropic", model="claude-haiku-4-5"))
    cv = _cv(tmp_path)
    deps = InitWizardDeps(
        validate_api_key=_noop_validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(
        cli.app, ["init", "--force"], input=_happy_input(cv, llm_provider="openai")
    )

    assert result.exit_code == 0, result.output
    config = load_config()
    assert config.provider == "openai"
    assert config.model == "gpt-6-luna"


def test_anthropic_invalid_key_retries_then_exits(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)

    async def validate(key: str, model: str, provider: str) -> None:
        assert provider == "anthropic"
        raise _auth_error()

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    input_lines = "\n".join(["anthropic", "bad-1", "bad-2", "bad-3", str(cv)])
    result = runner.invoke(cli.app, ["init"], input=input_lines)

    assert result.exit_code == 1, result.output
    assert "Invalid API key after 3 attempts" in result.output
    assert keyring.get_password(SERVICE_NAME, "anthropic") is None


def test_anthropic_network_error_exits_without_saving(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)

    async def validate(key: str, model: str, provider: str) -> None:
        raise _connection_error()

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(cli.app, ["init"], input="\n".join(["anthropic", "sk-any", str(cv)]))

    assert result.exit_code == 1, result.output
    assert "Network error" in result.output
    assert keyring.get_password(SERVICE_NAME, "anthropic") is None


def test_api_error_message_never_echoes_the_key(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = _cv(tmp_path)
    secret = "sk-secret-value-123"

    async def validate(key: str, model: str, provider: str) -> None:
        request = httpx2.Request("GET", "https://api.openai.com/v1/models/gpt-6-luna")
        response = httpx2.Response(500, request=request)
        raise openai.InternalServerError(f"boom for key {key}", response=response, body=None)

    deps = InitWizardDeps(
        validate_api_key=validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)
    result = runner.invoke(cli.app, ["init"], input="\n".join(["", secret, str(cv)]))

    assert result.exit_code == 1, result.output
    assert "API error validating key: InternalServerError (HTTP 500)" in result.output
    assert secret not in result.output


def test_init_country_prompt_accepts_names_or_two_letter_codes(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps = InitWizardDeps(
        validate_api_key=_noop_validate,
        provider_factory=lambda config: FakeProvider(config.model),
        run_command=lambda: None,
    )
    _patch_init_deps(monkeypatch, deps)

    result = runner.invoke(cli.app, ["init"], input=_happy_input(_cv(tmp_path)))

    assert result.exit_code == 0, result.output
    assert "Preferred countries (comma-separated names or two-letter ISO codes" in result.output
