import json

import typer


def write(payload: dict[str, object], *, indent: int | None = None) -> None:
    typer.echo(json.dumps(payload, indent=indent))


def success(warnings: list[str], **fields: object) -> None:
    write({"ok": True, "warnings": warnings, **fields})


def failure(message: str, *, field: str | None = None, file: str | None = None) -> None:
    error = {"message": message}
    if field is not None:
        error["field"] = field
    if file is not None:
        error["file"] = file
    write({"ok": False, "errors": [error]})
