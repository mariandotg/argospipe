import asyncio
import hmac
import json
import os
import secrets
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit, urlunsplit

from pydantic import BaseModel, Field, ValidationError

from argospipe import sarto
from argospipe.answers import (
    FormField,
    answers_version,
    fields_hash,
    load_answers,
    merge,
    split_fields,
)
from argospipe.config import (
    Config,
    Profile,
    db_path,
    kit_version,
    profile_version,
    serve_token_path,
)
from argospipe.core.models import JobRecord, RunMatch
from argospipe.db import connect, migrate
from argospipe.db.repo import (
    JobIdError,
    find_job_by_url,
    get_cached_fill,
    get_job,
    inbox_matches,
    latest_open_matches,
    resolve_job_id,
    save_fill,
    set_job_status,
)
from argospipe.llm.common import FILL_PROMPT_VERSION, KIT_PROMPT_VERSION, PROMPT_VERSION
from argospipe.llm.factory import fill_config, make_fill_provider
from argospipe.llm.provider import FillProvider, cost_usd
from argospipe.llm.schemas import FieldAnswer, FillAnswers

DEFAULT_PORT = 8765
MAX_BODY_BYTES = 1_000_000


def load_or_create_token(path: Path | None = None, rotate: bool = False) -> str:
    path = path or serve_token_path()
    if path.exists() and not rotate:
        return path.read_text(encoding="utf-8").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token)
    return token


class RevealRequest(BaseModel):
    variant: str
    lang: str | None = None


class AppliedRequest(BaseModel):
    job_id: str = Field(min_length=1)
    minutes: float = Field(ge=0, le=24 * 60)


class FillRequest(BaseModel):
    job_id: str = Field(min_length=1)
    fields: list[FormField] = Field(max_length=300)


class HttpError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class ServeContext:
    token: str
    config: Config
    profile: Profile
    fill_provider: Callable[[], FillProvider]
    reveal: Callable[[Path], None] = field(default_factory=lambda: reveal_in_file_manager)
    _resolved: tuple[int | None, Profile] | None = field(default=None, init=False)

    def resolve_profile(self) -> tuple[Profile, list[str]]:
        """`profile` plus the sarto variants, reread when the manifest mtime changes."""
        mtime = sarto.manifest_mtime(self.config)
        if self._resolved is not None and self._resolved[0] == mtime:
            return self._resolved[1], []
        profile, warnings = sarto.resolve_cvs(self.profile, self.config)
        self._resolved = (mtime, profile)
        return profile, warnings


def reveal_in_file_manager(path: Path) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", str(path)], check=False)
    else:
        subprocess.run(["xdg-open", str(path.parent)], check=False)


def _url_candidates(url: str) -> list[str]:
    parts = urlsplit(url)
    bare = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
    no_query = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    found: list[str] = []
    for candidate in (url, bare, no_query, no_query.rstrip("/"), no_query.rstrip("/") + "/"):
        if candidate not in found:
            found.append(candidate)
    return found


class Api:
    def __init__(self, ctx: ServeContext) -> None:
        self.ctx = ctx

    def _connect(self) -> sqlite3.Connection:
        conn = connect(db_path())
        migrate(conn)
        return conn

    def _profile(self) -> Profile:
        profile, warnings = self.ctx.resolve_profile()
        for warning in warnings:
            print(f"Warning: {warning}", file=sys.stderr)
        return profile

    def _latest(self, conn: sqlite3.Connection, profile: Profile) -> list[RunMatch]:
        version = profile_version(profile)
        return latest_open_matches(
            conn,
            version,
            PROMPT_VERSION,
            self.ctx.config.model,
            self.ctx.config.provider,
            kit_version(version, profile.cv_variants),
            KIT_PROMPT_VERSION,
        )

    def _entry(self, job: JobRecord, match: RunMatch | None, profile: Profile) -> dict[str, Any]:
        kit = match.kit if match else None
        cv = kit.cv_variant if kit and kit.cv_variant in profile.cv_files else None
        cv_path = profile.cv_path(cv, job.lang) if cv else None
        return {
            "id": job.fingerprint,
            "company": job.company,
            "title": job.title,
            "url": job.url,
            "lang": job.lang,
            "score": match.result.score if match else None,
            "kit": kit.model_dump() if kit else None,
            "cv": cv,
            "cv_file": cv_path.name if cv_path else None,
        }

    def jobs(self, query: str) -> dict[str, Any]:
        profile = self._profile()
        conn = self._connect()
        try:
            inbox = inbox_matches(
                conn,
                self._latest(conn, profile),
                threshold=profile.preferences.threshold,
                max_age_days=profile.preferences.max_age_days,
                today=datetime.now(UTC).date(),
            )
        finally:
            conn.close()
        needle = query.casefold()
        return {
            "jobs": [
                self._entry(match.job, match, profile)
                for match in inbox
                if needle in f"{match.job.company} {match.job.title}".casefold()
            ]
        }

    def job(self, url: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            fingerprint = next(
                (fp for c in _url_candidates(url) if (fp := find_job_by_url(conn, c))), None
            )
            if fingerprint is None:
                raise HttpError(404, "No stored offer has this URL. Pick it from the inbox.")
            return self._job_entry(conn, fingerprint)
        finally:
            conn.close()

    def job_by_id(self, job_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            return self._job_entry(conn, self._resolve(conn, job_id))
        finally:
            conn.close()

    def _job_entry(self, conn: sqlite3.Connection, fingerprint: str) -> dict[str, Any]:
        job = get_job(conn, fingerprint)
        if job is None:
            raise HttpError(404, "Unknown job.")
        profile = self._profile()
        latest = self._latest(conn, profile)
        match = next((m for m in latest if m.job.fingerprint == fingerprint), None)
        return self._entry(job, match, profile)

    def _resolve(self, conn: sqlite3.Connection, job_id: str) -> str:
        try:
            return resolve_job_id(conn, job_id)
        except JobIdError as exc:
            raise HttpError(404, str(exc)) from exc

    def _cv_path(self, variant: str, lang: str | None) -> Path:
        path = self._profile().cv_path(variant, lang)
        if path is None:
            raise HttpError(404, f"No cv_files entry for variant {variant!r} in profile.yaml.")
        path = path.expanduser()
        if not path.is_file():
            raise HttpError(404, f"Cannot read the CV file for {variant!r}.")
        return path

    def cv(self, variant: str, lang: str | None) -> tuple[bytes, str]:
        path = self._cv_path(variant, lang)
        try:
            return path.read_bytes(), path.name
        except OSError as exc:
            raise HttpError(404, f"Cannot read the CV file for {variant!r}.") from exc

    def reveal(self, body: RevealRequest) -> dict[str, Any]:
        self.ctx.reveal(self._cv_path(body.variant, body.lang))
        return {"ok": True}

    def applied(self, body: AppliedRequest) -> dict[str, Any]:
        conn = self._connect()
        try:
            fingerprint = self._resolve(conn, body.job_id)
            row = conn.execute(
                "SELECT note FROM job_status WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            set_job_status(
                conn,
                fingerprint,
                "applied",
                row["note"] if row else None,
                datetime.now(UTC).isoformat(),
                minutes=round(body.minutes, 1),
            )
            conn.commit()
        finally:
            conn.close()
        return {"id": fingerprint, "status": "applied", "minutes": round(body.minutes, 1)}

    def fill(self, body: FillRequest) -> dict[str, Any]:
        answers = load_answers()
        for_llm, human = split_fields(body.fields, answers)
        config = fill_config(self.ctx.config)
        conn = self._connect()
        try:
            fingerprint = self._resolve(conn, body.job_id)
            job = get_job(conn, fingerprint)
            if job is None:
                raise HttpError(404, "Unknown job.")
            llm_answers: list[FieldAnswer] = []
            cost = 0.0
            cached = False
            if for_llm:
                key = (
                    fingerprint,
                    fields_hash(for_llm),
                    answers_version(profile_version(self.ctx.profile), answers),
                    FILL_PROMPT_VERSION,
                    config.model,
                )
                stored = get_cached_fill(conn, *key)
                if stored is not None:
                    llm_answers = FillAnswers.model_validate_json(stored).answers
                    cached = True
                else:
                    result, usage = asyncio.run(
                        self.ctx.fill_provider().fill(
                            self.ctx.profile.profile,
                            answers.facts,
                            job,
                            [field.model_dump() for field in for_llm],
                        )
                    )
                    cost = cost_usd(usage, config.pricing[config.model])
                    save_fill(
                        conn,
                        *key,
                        result.model_dump_json(),
                        usage.tokens_in,
                        usage.tokens_out,
                        cost,
                        datetime.now(UTC).isoformat(),
                    )
                    conn.commit()
                    llm_answers = result.answers
        finally:
            conn.close()
        results = merge(body.fields, human, llm_answers)
        return {
            "fields": [result.model_dump() for result in results],
            "cost_usd": cost,
            "cached": cached,
        }


def _make_handler(ctx: ServeContext, port: int) -> type[BaseHTTPRequestHandler]:
    api = Api(ctx)
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "argospipe"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _origin(self) -> str | None:
            return self.headers.get("Origin")

        def _send(
            self,
            status: int,
            body: bytes,
            content_type: str,
            extra: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            origin = self._origin()
            if origin and origin.startswith("chrome-extension://"):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Expose-Headers", "X-Filename")
                self.send_header("Vary", "Origin")
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: dict[str, Any]) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json")

        def _check(self) -> None:
            if self.headers.get("Host") not in allowed_hosts:
                raise HttpError(403, "Bad Host header.")
            origin = self._origin()
            if origin is not None and not origin.startswith("chrome-extension://"):
                raise HttpError(403, "Origin not allowed.")
            auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(auth.encode(), f"Bearer {ctx.token}".encode()):
                raise HttpError(401, "Missing or wrong token.")

        def _body[M: BaseModel](self, model: type[M]) -> M:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                raise HttpError(413, "Body too large.")
            try:
                return model.model_validate_json(self.rfile.read(length))
            except ValidationError as exc:
                raise HttpError(400, f"Invalid body: {exc.error_count()} errors.") from exc

        def _handle(self, route: Callable[[], None]) -> None:
            try:
                self._check()
                route()
            except HttpError as exc:
                self._json(exc.status, {"error": str(exc)})
            except Exception as exc:
                self._json(502, {"error": f"{type(exc).__name__}: {exc}"})

        def do_OPTIONS(self) -> None:
            origin = self._origin()
            if not origin or not origin.startswith("chrome-extension://"):
                self._json(403, {"error": "Origin not allowed."})
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Vary", "Origin")
            self.end_headers()

        def do_GET(self) -> None:
            self._handle(self._get)

        def do_POST(self) -> None:
            self._handle(self._post)

        def _get(self) -> None:
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)
            path = parts.path
            if path == "/health":
                self._json(200, {"ok": True})
            elif path == "/jobs":
                self._json(200, api.jobs(query.get("q", [""])[0]))
            elif path == "/job" and "url" in query:
                self._json(200, api.job(query["url"][0]))
            elif path == "/job" and "id" in query:
                self._json(200, api.job_by_id(query["id"][0]))
            elif path.startswith("/cv/"):
                lang = query.get("lang", [None])[0]
                data, name = api.cv(unquote(path.removeprefix("/cv/")), lang)
                self._send(200, data, "application/pdf", {"X-Filename": quote(name)})
            else:
                raise HttpError(404, "Not found.")

        def _post(self) -> None:
            path = urlsplit(self.path).path
            if path == "/applied":
                self._json(200, api.applied(self._body(AppliedRequest)))
            elif path == "/fill":
                self._json(200, api.fill(self._body(FillRequest)))
            elif path == "/reveal":
                self._json(200, api.reveal(self._body(RevealRequest)))
            else:
                raise HttpError(404, "Not found.")

    return Handler


def make_server(ctx: ServeContext, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), _make_handler(ctx, port))
    if port == 0:
        actual = server.server_address[1]
        server.RequestHandlerClass = _make_handler(ctx, actual)
    return server


def default_context(token: str, config: Config, profile: Profile) -> ServeContext:
    return ServeContext(
        token=token,
        config=config,
        profile=profile,
        fill_provider=lambda: make_fill_provider(config),
    )
