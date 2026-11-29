"""A person's own records, kept as plain files: partners/data/<agent>/*.csv|json.

The files in partners/data are the starting point (a fictional person). At startup and on
/sim/reset they are copied to a working directory; a write appends to memory and to the working
copy, so the files in the repo never change. Only the person reads or writes these records (the
Hub with this agent's hub_key, spec §3 `records.*`); `rules.py` derives conclusion labels from
them for the other agents. Nothing here logs a value.
"""

from __future__ import annotations

import csv
import json
import math
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


class RecordError(ValueError):
    """A record or a request that cannot be used; the message names fields, never values."""


@dataclass(frozen=True)
class Column:
    name: str
    type: str  # time | date | clock | int | float | text | choice
    required: bool = True
    low: float | None = None
    high: float | None = None
    choices: tuple[str, ...] = ()
    default: Any = None
    max_len: int = 40


@dataclass(frozen=True)
class Kind:
    name: str
    file: str
    columns: tuple[Column, ...]
    key: str  # the column records are ordered and filtered (`since`) by
    label: str  # Korean name, for chat replies

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


TIME = Column("time", "time", required=False)
# Documents (not record kinds) the person may change through chat: the diet agent's daily goals.
WRITABLE = {"goals.json"}

KINDS: dict[str, dict[str, Kind]] = {
    "health": {
        "glucose": Kind(
            "glucose",
            "glucose.csv",
            (
                TIME,
                Column("mg_dl", "int", low=20, high=600),
                Column("source", "choice", False, choices=("cgm", "manual"), default="manual"),
            ),
            "time",
            "혈당",
        ),
        "heart_rate": Kind(
            "heart_rate",
            "heart_rate.csv",
            (
                TIME,
                Column("bpm", "int", low=30, high=220),
                Column("source", "choice", False, choices=("watch", "manual"), default="manual"),
            ),
            "time",
            "심박",
        ),
        "sleep": Kind(
            "sleep",
            "sleep.csv",
            (
                Column("night", "date", required=False),
                Column("bed", "clock", required=False),
                Column("wake", "clock", required=False),
                Column("hours", "float", low=0, high=16),
            ),
            "night",
            "수면",
        ),
        "stress": Kind(
            "stress",
            "stress.csv",
            (
                TIME,
                Column("index", "int", low=0, high=100),
                Column("source", "choice", False, choices=("watch", "manual"), default="manual"),
            ),
            "time",
            "스트레스",
        ),
    },
    "diet": {
        "meals": Kind(
            "meals",
            "meals.csv",
            (
                TIME,
                Column("meal", "choice", False, choices=("아침", "점심", "저녁", "간식")),
                Column("food", "text"),
                Column("carb_g", "float", False, low=0, high=500),
                Column("protein_g", "float", False, low=0, high=500),
                Column("fat_g", "float", False, low=0, high=500),
            ),
            "time",
            "식사",
        ),
    },
    "workout": {
        "workouts": Kind(
            "workouts",
            "workouts.csv",
            (
                TIME,
                Column(
                    "kind",
                    "choice",
                    choices=(
                        "walk",
                        "run",
                        "cycling",
                        "swim",
                        "lower_body_strength",
                        "upper_body_strength",
                        "strength",
                        "stretching",
                        "yoga",
                        "other",
                    ),
                ),  # fmt: skip
                Column("minutes", "int", low=1, high=600),
                Column("note", "text", required=False, max_len=60),
            ),
            "time",
            "운동",
        ),
        "inbody": Kind(
            "inbody",
            "inbody.json",
            (
                Column("date", "date", required=False),
                Column("weight_kg", "float", low=20, high=300),
                Column("skeletal_muscle_kg", "float", False, low=5, high=100),
                Column("body_fat_pct", "float", False, low=1, high=80),
            ),
            "date",
            "인바디",
        ),
    },
}

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
STAMP = "%Y-%m-%d %H:%M"


def parse_when(value: Any) -> datetime:
    """'2026-11-30', '2026-11-30 19:10' or ISO 8601 ('2026-11-30T19:10:00Z') -> naive datetime."""
    if not isinstance(value, str) or not value.strip():
        raise RecordError("time must be a date or a date and time")
    text = value.strip().replace("Z", "+00:00")
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        raise RecordError("time must be a date or a date and time") from None
    return when.replace(tzinfo=None, second=0, microsecond=0)


def _value(column: Column, value: Any, now: datetime) -> Any:
    if value is None or value == "":
        if column.type == "time":
            return now.strftime(STAMP)
        if column.type == "date" and column.name in ("date", "night"):
            day = now - timedelta(days=1) if column.name == "night" else now
            return day.strftime("%Y-%m-%d")
        if column.required:
            raise RecordError(f"{column.name} is required")
        return column.default
    if column.type == "time":
        return parse_when(value).strftime(STAMP)
    if column.type == "date":
        if not isinstance(value, str) or not _DATE.match(value):
            raise RecordError(f"{column.name} must be YYYY-MM-DD")
        return value
    if column.type == "clock":
        if not isinstance(value, str) or not _CLOCK.match(value):
            raise RecordError(f"{column.name} must be HH:MM")
        return value
    if column.type in ("int", "float"):
        if isinstance(value, bool):
            raise RecordError(f"{column.name} must be a number")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise RecordError(f"{column.name} must be a number") from None
        if not math.isfinite(number):
            raise RecordError(f"{column.name} must be a number")
        if (column.low is not None and number < column.low) or (
            column.high is not None and number > column.high
        ):
            raise RecordError(f"{column.name} must be {column.low:g}..{column.high:g}")
        if column.type == "int":
            return round(number)
        return int(number) if number.is_integer() else round(number, 1)
    if column.type == "choice":
        if value not in column.choices:
            raise RecordError(f"{column.name} must be one of {', '.join(column.choices)}")
        return value
    if not isinstance(value, str) or len(value.strip()) > column.max_len:
        raise RecordError(f"{column.name} must be text of at most {column.max_len} characters")
    return value.strip()


def normalize(kind: Kind, record: Any, now: datetime) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise RecordError("record must be an object")
    unknown = [k for k in record if kind.column(k) is None]
    if unknown:
        raise RecordError(f"unknown fields for {kind.name}: {', '.join(map(str, unknown))}")
    return {c.name: _value(c, record.get(c.name), now) for c in kind.columns}


class RecordBook:
    """One agent's records: the seed files copied to `work_dir`, plus what was written since."""

    def __init__(self, agent_id: str, data_dir: Path, work_dir: Path) -> None:
        self.kinds = KINDS[agent_id]
        self.seed_dir = data_dir / agent_id
        self.work_dir = work_dir
        self.records: dict[str, list[dict[str, Any]]] = {}
        self.foods: dict[str, dict[str, Any]] = {}
        self.reset()

    def reset(self) -> None:
        """Back to the seed files, on disk and in memory."""
        self.work_dir.mkdir(parents=True, exist_ok=True)
        for path in self.seed_dir.iterdir():
            if path.is_file():
                shutil.copyfile(path, self.work_dir / path.name)
        seed_time = datetime(2000, 1, 1)
        self.records = {
            name: sorted(
                (normalize(kind, row, seed_time) for row in self._load(kind)),
                key=lambda r, k=kind.key: r[k],
            )
            for name, kind in self.kinds.items()
        }
        foods = self.work_dir / "foods.csv"
        self.foods = {}
        if foods.exists():
            with open(foods, encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    macros = {k: float(row[k]) for k in ("carb_g", "protein_g", "fat_g")}
                    self.foods[row["food"]] = {
                        k: int(v) if v.is_integer() else v for k, v in macros.items()
                    }

    def _load(self, kind: Kind) -> list[dict[str, Any]]:
        path = self.work_dir / kind.file
        if kind.file.endswith(".json"):
            return json.loads(path.read_text(encoding="utf-8"))
        with open(path, encoding="utf-8", newline="") as f:
            return [{k: v for k, v in row.items() if v != ""} for row in csv.DictReader(f)]

    def document(self, name: str) -> Any:
        """A JSON file of the agent that is not a record kind (plans, targets)."""
        return json.loads((self.work_dir / name).read_text(encoding="utf-8"))

    def save_document(self, name: str, data: Any) -> None:
        """Replace one of the documents the person may change (WRITABLE) in the working folder;
        /sim/reset brings the seed back."""
        if name not in WRITABLE:
            raise RecordError(f"{name} cannot be changed")
        path = self.work_dir / name
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def kind(self, name: Any) -> Kind:
        if not isinstance(name, str) or name not in self.kinds:
            raise RecordError(f"kind must be one of {', '.join(self.kinds)}")
        return self.kinds[name]

    def all(self, name: str) -> list[dict[str, Any]]:
        """Every record of a kind, oldest first."""
        return self.records[name]

    def read(
        self, name: Any, since: Any = None, limit: Any = 20, until: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Newest first, at most `limit`, only those at or after `since` and at or before `until`
        (the simulated clock: the seed files already hold the rest of the scenario's readings)."""
        kind = self.kind(name)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise RecordError("limit must be 1..200")
        fmt = STAMP if kind.key == "time" else "%Y-%m-%d"
        rows = self.records[kind.name]
        if since is not None:
            start = parse_when(since).strftime(fmt)
            rows = [r for r in rows if r[kind.key] >= start]
        if until is not None:
            end = until.strftime(fmt)
            rows = [r for r in rows if r[kind.key] <= end]
        return [dict(r) for r in reversed(rows[-limit:])]

    def write(self, name: Any, record: Any, now: datetime) -> dict[str, Any]:
        kind = self.kind(name)
        row = normalize(kind, record, now)
        if kind.name == "meals":
            known = self.foods.get(row["food"], {})
            for macro, value in known.items():
                if row.get(macro) is None:
                    row[macro] = value
            if row.get("meal") is None:
                row["meal"] = meal_of(parse_when(row["time"]))
        self.records[kind.name].append(row)
        self.records[kind.name].sort(key=lambda r: r[kind.key])
        self._save(kind, row)
        return dict(row)

    def _save(self, kind: Kind, row: dict[str, Any]) -> None:
        path = self.work_dir / kind.file
        if kind.file.endswith(".json"):
            path.write_text(
                json.dumps(self.records[kind.name], ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return
        with open(path, "a", encoding="utf-8", newline="") as f:
            csv.writer(f).writerow(
                ["" if row[c.name] is None else row[c.name] for c in kind.columns]
            )


def meal_of(when: datetime) -> str:
    if 5 <= when.hour < 11:
        return "아침"
    if 11 <= when.hour < 16:
        return "점심"
    if 17 <= when.hour < 22:
        return "저녁"
    return "간식"
