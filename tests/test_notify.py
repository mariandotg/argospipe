import json
import smtplib
import sqlite3
from email.message import EmailMessage
from pathlib import Path

import keyring
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from argospipe import config, notify, pipeline
from argospipe.cli import app
from argospipe.config import Config, NotifyConfig, db_path
from tests.test_pipeline import PROFILE, FakeProvider, raw

runner = CliRunner()
SECRET = "s3cret-smtp-password"
SETTINGS = NotifyConfig(host="smtp.example.com", user="bot@example.com", to="me@example.com")


class FakeTransport:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.sent: list[tuple[NotifyConfig, str, EmailMessage]] = []

    def __call__(self, settings: NotifyConfig, password: str, message: EmailMessage) -> None:
        if self.error:
            raise self.error
        self.sent.append((settings, password, message))

    def body(self, index: int = -1) -> str:
        return str(self.sent[index][2].get_content())


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(config.HOME_ENV, str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv(notify.PASSWORD_ENV, SECRET)
    return tmp_path


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> FakeTransport:
    fake = FakeTransport()
    monkeypatch.setattr(notify, "smtp_send", fake)
    return fake


def configure(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    companies: list[str],
    settings: NotifyConfig | None = SETTINGS,
    scores: dict[str, int] | None = None,
) -> None:
    jobs = [raw("Senior Backend Engineer", company) for company in companies]
    jobs_file = home / "jobs.json"
    jobs_file.write_text(json.dumps([j.model_dump(exclude={"missing_description"}) for j in jobs]))
    config.save_config(Config(sources=[config.FileSourceConfig(path=jobs_file)], notify=settings))
    config.save_profile(PROFILE)
    provider = FakeProvider(scores=scores)
    monkeypatch.setattr(pipeline, "make_provider", lambda _: provider)


def run(*args: str) -> str:
    result = runner.invoke(app, ["run", "--no-open", *args])
    assert result.exit_code == 0, result.output
    return result.output


def notified() -> int:
    with sqlite3.connect(db_path()) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0])


def test_run_mails_new_matches_once(
    home: Path, monkeypatch: pytest.MonkeyPatch, transport: FakeTransport
) -> None:
    configure(home, monkeypatch, ["Acme"], scores={"Acme": 91})

    output = run()
    run()

    assert len(transport.sent) == 1
    settings, password, message = transport.sent[0]
    assert (settings.host, settings.port) == ("smtp.example.com", 587)
    assert password == SECRET
    assert (message["From"], message["To"]) == ("bot@example.com", "me@example.com")
    for text in (
        "Senior Backend Engineer",
        "Acme",
        "91",
        "https://example.com/Acme/Senior Backend Engineer",
    ):
        assert text in transport.body()
    assert SECRET not in output
    for path in home.iterdir():
        assert SECRET.encode() not in path.read_bytes() if path.is_file() else True


def test_min_score_filters_matches(
    home: Path, monkeypatch: pytest.MonkeyPatch, transport: FakeTransport
) -> None:
    settings = SETTINGS.model_copy(update={"min_score": 85})
    configure(home, monkeypatch, ["Acme", "Globex"], settings, {"Acme": 85, "Globex": 84})

    run()

    assert "Acme" in transport.body()
    assert "Globex" not in transport.body()


def test_max_ten_per_run_and_the_rest_next_run(
    home: Path, monkeypatch: pytest.MonkeyPatch, transport: FakeTransport
) -> None:
    companies = [f"Company{n:02d}" for n in range(12)]
    configure(home, monkeypatch, companies, scores={"Company11": 70, "Company10": 71})

    run()
    assert transport.body().count("https://") == 10
    assert "Company11" not in transport.body()
    run()

    assert transport.body().count("https://") == 2
    assert notified() == 12


def test_failed_send_warns_without_password_and_retries(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(home, monkeypatch, ["Acme"])
    broken = FakeTransport(smtplib.SMTPAuthenticationError(535, f"bad {SECRET}".encode()))
    monkeypatch.setattr(notify, "smtp_send", broken)

    output = run("--json")

    data = json.loads(output)
    assert "SMTPAuthenticationError" in data["warnings"][0]
    assert SECRET not in output
    assert notified() == 0

    working = FakeTransport()
    monkeypatch.setattr(notify, "smtp_send", working)
    run()
    assert len(working.sent) == 1


def test_missing_password_warns_and_sends_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch, transport: FakeTransport
) -> None:
    configure(home, monkeypatch, ["Acme"])
    monkeypatch.delenv(notify.PASSWORD_ENV)
    monkeypatch.setattr(keyring, "get_password", lambda *_: None)

    output = run()

    assert notify.PASSWORD_ENV in output
    assert transport.sent == []


def test_password_from_keychain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(notify.PASSWORD_ENV, raising=False)
    monkeypatch.setattr(keyring, "get_password", lambda service, user: f"{service}/{user}")

    assert notify.get_smtp_password() == "argospipe/smtp"


def test_no_notify_section_and_dry_run_send_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch, transport: FakeTransport
) -> None:
    configure(home, monkeypatch, ["Acme"], settings=None)
    run()
    configure(home, monkeypatch, ["Acme"])
    run("--dry-run")

    assert transport.sent == []


def test_config_errors_do_not_echo_a_password() -> None:
    with pytest.raises(ValidationError) as error:
        Config.model_validate({"notify": {"host": "h", "password": SECRET}})

    assert SECRET not in str(error.value)


@pytest.mark.parametrize("port, factory", [(587, "SMTP"), (465, "SMTP_SSL")])
def test_smtp_send_encrypts_before_login(
    monkeypatch: pytest.MonkeyPatch, port: int, factory: str
) -> None:
    calls: list[str] = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, **kwargs: object) -> None:
            calls.append("connect")

        def __enter__(self) -> "FakeSMTP":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def starttls(self, **kwargs: object) -> None:
            calls.append("starttls")

        def login(self, user: str, password: str) -> None:
            calls.append("login")

        def send_message(self, message: EmailMessage) -> None:
            calls.append("send")

    monkeypatch.setattr(smtplib, factory, FakeSMTP)

    notify.smtp_send(SETTINGS.model_copy(update={"port": port}), SECRET, EmailMessage())

    expected = ["connect", "login", "send"]
    if port != 465:
        expected.insert(1, "starttls")
    assert calls == expected
