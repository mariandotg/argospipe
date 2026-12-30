import csv
import json
import re
from datetime import date

from pydantic import ValidationError

from argospipe.config import FileSourceConfig
from argospipe.sources.base import RawJob

_RAW_JOB_FIELDS = frozenset(RawJob.model_fields)
_REQUIRED_FIELDS = ("title", "company", "url")
_SIGNAL_FIELDS = (
    "applications_count",
    "salary_min",
    "salary_max",
    "salary_currency",
    "salary_period",
)
_DAY_FIRST_DATE = re.compile(r"(\d{1,2})([/-])(\d{1,2})\2(\d{4})", re.ASCII)


def _iso_date(value: object) -> str | None:
    """Return `value` as an ISO date or datetime, or None if it is unreadable."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        if match := _DAY_FIRST_DATE.fullmatch(text):
            day, _, month, year = match.groups()
            return date(int(year), int(month), int(day)).isoformat()
        date.fromisoformat(text[:10])
    except ValueError:
        return None
    return text


class FileSource:
    name: str = "file"
    config: FileSourceConfig

    def __init__(self, config: FileSourceConfig) -> None:
        self.config = config
        self.errors: list[str] = []
        self.discarded_rows = 0

    async def fetch(self) -> list[RawJob]:
        self.errors.clear()
        extension = self.config.path.suffix.lower()

        if extension == ".csv":
            records = self._read_csv()
        elif extension == ".json":
            records = self._read_json()
        else:
            raise ValueError(
                f"Unsupported file source extension {extension or '(none)'!r}; "
                "expected .csv or .json"
            )

        jobs = []
        for row_number, record in enumerate(records, start=1):
            job = self._parse_record(record, row_number)
            if job is not None:
                jobs.append(job)
        self.discarded_rows = len(records) - len(jobs)
        return jobs

    def _read_csv(self) -> list[object]:
        records: list[object] = []
        with self.config.path.open(encoding="utf-8-sig", newline="") as csv_file:
            header = csv_file.readline()
            csv_file.seek(0)
            delimiter = ";" if header.count(";") > header.count(",") else ","
            for row in csv.DictReader(csv_file, delimiter=delimiter):
                record: dict[str, object] = {}
                for key, value in row.items():
                    if key is not None:
                        record[key] = value
                records.append(record)
        return records

    def _read_json(self) -> list[object]:
        content = self.config.path.read_text(encoding="utf-8")
        if not content.strip():
            return []

        data = json.loads(content)
        if not isinstance(data, list):
            raise ValueError("JSON file source must contain a list of objects")
        return data

    def _parse_record(self, record: object, row_number: int) -> RawJob | None:
        if not isinstance(record, dict):
            self.errors.append(f"row {row_number}: expected an object")
            return None

        missing = [
            field
            for field in _REQUIRED_FIELDS
            if record.get(field) is None
            or (isinstance(record.get(field), str) and not record[field].strip())
        ]
        if missing:
            self.errors.append(f"row {row_number}: missing required field(s): {', '.join(missing)}")
            return None

        values = {field: record[field] for field in _RAW_JOB_FIELDS if field in record}
        for field in _SIGNAL_FIELDS:
            if isinstance(values.get(field), str) and not values[field].strip():
                values[field] = None
        if not values.get("source"):
            values["source"] = "file"
        external_id = values.get("external_id")
        if type(external_id) in (int, float):
            values["external_id"] = str(external_id)
        if not values.get("external_id"):
            values["external_id"] = values["url"]

        posted_at = values.get("posted_at")
        if posted_at is not None:
            values["posted_at"] = _iso_date(posted_at)
            blank = isinstance(posted_at, str) and not posted_at.strip()
            if values["posted_at"] is None and not blank:
                self.errors.append(
                    f"row {row_number}: unreadable posted_at {posted_at!r}, "
                    "expected YYYY-MM-DD or DD/MM/YYYY; date ignored"
                )

        try:
            return RawJob.model_validate(values)
        except ValidationError as error:
            invalid = ", ".join(
                f"{detail['loc'][0]} {detail['input']!r}" for detail in error.errors()
            )
            self.errors.append(f"row {row_number}: invalid {invalid}")
            return None
