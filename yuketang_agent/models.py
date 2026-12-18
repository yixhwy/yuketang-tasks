from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Course:
    classroom_id: str
    course_id: str
    name: str
    class_name: str = ""
    teacher: str = ""
    term: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaskItem:
    id: str
    title: str
    kind: str
    type_source: str = ""
    leaf_type: int | None = None
    unfinished: bool | None = None
    scored: bool | None = None
    deadline_ms: int | None = None
    status: str = ""
    locked: bool = False
    leaf_id: str | None = None
    activity_id: str | None = None
    courseware_id: str | None = None
    sources: list[str] = field(default_factory=list)
    score_evidence: list[str] = field(default_factory=list)
    unfinished_evidence: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
