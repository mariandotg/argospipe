import hashlib
import json
import os
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from platformdirs import user_data_dir
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

APP_NAME = "argospipe"
HOME_ENV = "ARGOSPIPE_HOME"

Seniority = Literal["intern", "junior", "semi-senior", "senior", "lead", "principal"]
Modality = Literal["remote", "hybrid", "onsite"]
Region = Literal["eu"]


def data_dir() -> Path:
    override = os.environ.get(HOME_ENV)
    return Path(override) if override else Path(user_data_dir(APP_NAME))


def profile_path() -> Path:
    return data_dir() / "profile.yaml"


def config_path() -> Path:
    return data_dir() / "config.yaml"


def db_path() -> Path:
    return data_dir() / "argospipe.db"


def reports_dir() -> Path:
    return data_dir() / "reports"


def serve_token_path() -> Path:
    return data_dir() / "serve_token"


def answers_path() -> Path:
    return data_dir() / "answers.yaml"


class CandidateProfile(BaseModel):
    roles: list[str] = []
    seniority: Seniority | None = None
    years_experience: int | None = None
    stack: list[str] = []
    languages: list[str] = []
    highlights: list[str] = []


class Preferences(BaseModel):
    modalities: list[Modality] = []
    countries: list[str] = []
    residence_country: str | None = None
    min_seniority: Seniority | None = None
    excluded_companies: list[str] = []
    threshold: int = 70
    max_age_days: int | None = Field(default=None, gt=0)
    preferred_languages: list[str] = []


class Profile(BaseModel):
    profile: CandidateProfile = CandidateProfile()
    preferences: Preferences = Preferences()
    cv_variants: dict[str, list[str]] = {}
    cv_files: dict[str, Path | dict[str, Path]] = {}

    def cv_path(self, variant: str, lang: str | None = None) -> Path | None:
        entry = self.cv_files.get(variant)
        if entry is None or isinstance(entry, Path):
            return entry
        return entry.get(lang or "en") or entry.get("en") or next(iter(entry.values()), None)


class NotionFields(BaseModel):
    title: str
    company: str
    location: str
    url: str
    description: str
    posted_at: str | None = None
    source_name: str | None = None


class NotionWriteback(BaseModel):
    score: str = "Argos score"
    status: str = "Argos estado"
    reason: str = "Argos motivo"
    summary: str = "Argos resumen"
    gaps: str = "Argos gaps"


class NotionSourceConfig(BaseModel):
    type: Literal["notion"] = "notion"
    database_id: str
    fields: NotionFields
    skip_statuses: list[str] = ["Closed"]
    writeback: NotionWriteback = NotionWriteback()


class FileSourceConfig(BaseModel):
    type: Literal["file"] = "file"
    path: Path


class AtsSourceConfig(BaseModel):
    type: Literal["ats"] = "ats"
    ats: Literal["greenhouse", "lever", "ashby", "bamboohr", "recruitee"]
    slug: str
    name: str | None = None
    region: Region | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_region(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if self.region is None:
            data.pop("region", None)
        return data


GetOnBoardCategory = Literal[
    "programming", "sysadmin-devops-qa", "machine-learning-ai", "data-science-analytics"
]
RemoteModality = Literal["fully_remote", "remote_local", "hybrid", "no_remote"]


class GetOnBoardSourceConfig(BaseModel):
    type: Literal["getonboard"] = "getonboard"
    categories: list[GetOnBoardCategory] = ["programming", "sysadmin-devops-qa"]
    remote_modalities: list[RemoteModality] = ["fully_remote"]


class EpamSourceConfig(BaseModel):
    type: Literal["epam"] = "epam"
    country: str = "Argentina"


class HimalayasSourceConfig(BaseModel):
    type: Literal["himalayas"] = "himalayas"
    country: str = "AR"
    queries: list[str] = ["backend", "java", "node", "python", "tech lead"]
    max_pages: int = Field(default=5, ge=1, le=50)


class JobicySourceConfig(BaseModel):
    type: Literal["jobicy"] = "jobicy"
    geo: str = "argentina,latam"
    industry: str = "engineering"
    level: str = "senior"


SourceConfig = Annotated[
    NotionSourceConfig
    | FileSourceConfig
    | AtsSourceConfig
    | GetOnBoardSourceConfig
    | EpamSourceConfig
    | HimalayasSourceConfig
    | JobicySourceConfig,
    Field(discriminator="type"),
]


class ModelPrice(BaseModel):
    input_per_mtok: float
    output_per_mtok: float


class NotifyConfig(BaseModel):
    """Mail alerts over SMTP. The password is never here: see `argospipe.notify`."""

    host: str
    port: int = Field(default=587, ge=1, le=65535)
    user: str
    to: str
    min_score: int | None = Field(default=None, ge=0, le=100)


class Config(BaseModel):
    # A password written here by mistake must not show up in a validation error.
    model_config = ConfigDict(hide_input_in_errors=True)

    provider: Literal["anthropic", "openai"] = "openai"
    model: str = "gpt-6-luna"
    max_matches_per_run: int = 15
    max_cost_per_run_usd: float = 1.0
    kit_threshold: int = Field(default=80, ge=0, le=100)
    max_applications: int = Field(default=300, gt=0)
    fill_provider: Literal["anthropic", "openai"] | None = None
    fill_model: str | None = None
    match_concurrency: int = 4
    close_after_days: int = 14
    source_timeout_s: float = Field(default=120.0, gt=0)
    sarto_home: Path | None = None
    pricing: dict[str, ModelPrice] = {
        "gpt-6-luna": ModelPrice(input_per_mtok=0.10, output_per_mtok=0.50),
        "claude-haiku-4-5": ModelPrice(input_per_mtok=1.0, output_per_mtok=5.0),
    }
    sources: list[SourceConfig] = []
    notify: NotifyConfig | None = None

    @model_validator(mode="before")
    @classmethod
    def infer_provider_from_legacy_model(cls, data: Any) -> Any:
        if not isinstance(data, dict) or "provider" in data:
            return data
        model = data.get("model")
        if isinstance(model, str) and model.startswith("claude-"):
            return {**data, "provider": "anthropic"}
        return data


def _load_yaml[M: BaseModel](path: Path, model: type[M]) -> M:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return model.model_validate(data)


def _save_yaml(path: Path, model: BaseModel) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = model.model_dump(mode="json")
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


def load_profile(path: Path | None = None) -> Profile:
    return _load_yaml(path or profile_path(), Profile)


def save_profile(profile: Profile, path: Path | None = None) -> None:
    _save_yaml(path or profile_path(), profile)


def load_config(path: Path | None = None) -> Config:
    return _load_yaml(path or config_path(), Config)


def save_config(config: Config, path: Path | None = None) -> None:
    _save_yaml(path or config_path(), config)


def _short_hash(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def profile_version(profile: Profile) -> str:
    return _short_hash(profile.model_dump(mode="json", include={"profile", "preferences"}))


def kit_version(profile_version: str, cv_variants: dict[str, list[str]]) -> str:
    return _short_hash([profile_version, cv_variants])
