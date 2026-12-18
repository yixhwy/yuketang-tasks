from __future__ import annotations

import json
import html
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .client import YktClient, YktError
from .models import Course, TaskItem

BEIJING = timezone(timedelta(hours=8))

LEAF_TYPE_KIND = {
    0: "video",
    2: "other",
    3: "announcement",
    4: "discussion",
    5: "exam",
    6: "homework",
    8: "class",
    19: "homework",
}

KIND_LABELS = {
    "exam": "考试",
    "discussion": "讨论",
    "homework": "作业",
    "video": "视频",
    "announcement": "公告",
    "class": "课堂/签到",
    "other": "其他",
    "unknown": "未知",
}


class CourseLookupError(RuntimeError):
    def __init__(self, message: str, candidates: list[Course] | None = None):
        super().__init__(message)
        self.candidates = candidates or []


def _norm(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value in (0, 1):
            return bool(value)
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "y", "是"):
            return True
        if text in ("false", "0", "no", "n", "否"):
            return False
    return None


def to_int(value: Any) -> int | None:
    try:
        if value is None or value == "":
            return None
        return int(value)
    except Exception:
        return None


def to_ms(value: Any) -> int | None:
    try:
        number = float(value)
    except Exception:
        return None
    if number <= 0:
        return None
    if number >= 1_000_000_000_000:
        return int(number)
    if number >= 1_000_000_000:
        return int(number * 1000)
    return None


def strip_html_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        try:
            value = json.dumps(value, ensure_ascii=False)
        except Exception:
            value = str(value)
    text = str(value)
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def format_ms(value: int | None) -> str:
    if not value:
        return ""
    return datetime.fromtimestamp(value / 1000.0, tz=BEIJING).strftime("%Y-%m-%d %H:%M")


def find_first(obj: Any, keys: Iterable[str], depth: int = 0) -> Any:
    if depth > 7:
        return None
    if isinstance(obj, dict):
        for key in keys:
            if key in obj and obj[key] is not None and obj[key] != "":
                return obj[key]
        for value in obj.values():
            if isinstance(value, (dict, list)):
                found = find_first(value, keys, depth + 1)
                if found is not None:
                    return found
    elif isinstance(obj, list):
        for value in obj[:100]:
            if isinstance(value, (dict, list)):
                found = find_first(value, keys, depth + 1)
                if found is not None:
                    return found
    return None


def _find_many(obj: Any, keys: Iterable[str], out: list[tuple[str, Any]],
               depth: int = 0) -> None:
    if depth > 8:
        return
    if isinstance(obj, dict):
        for key in keys:
            if key in obj and obj[key] not in (None, ""):
                out.append((key, obj[key]))
        for value in obj.values():
            if isinstance(value, (dict, list)):
                _find_many(value, keys, out, depth + 1)
    elif isinstance(obj, list):
        for value in obj:
            if isinstance(value, (dict, list)):
                _find_many(value, keys, out, depth + 1)


def _content_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _collect_candidates(progress_data: Any) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "leaf_type" in node and ("id" in node or "name" in node):
                ident = str(node.get("id") or node.get("leaf_id") or node.get("name"))
                if ident and ident not in found:
                    found[ident] = node
                    order.append(ident)
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                if isinstance(value, (dict, list)):
                    walk(value)

    walk(progress_data)
    return [found[key] for key in order]


def _leaf_type(obj: dict[str, Any]) -> int | None:
    for key in ("leaf_type", "leaf_type_id", "leafType", "leafTypeId"):
        if key in obj:
            value = to_int(obj.get(key))
            if value is not None:
                return value
    return to_int(find_first(obj, ("leaf_type_id", "leaf_type")))


def _kind_from_leaf_type(leaf_type: int | None) -> str:
    if leaf_type is None:
        return "unknown"
    return LEAF_TYPE_KIND.get(leaf_type, "unknown")


def _scored_from(obj: dict[str, Any]) -> tuple[bool | None, str]:
    for key in ("is_score", "is_scored", "isScore", "scored"):
        if key in obj:
            parsed = parse_bool(obj.get(key))
            if parsed is not None:
                return parsed, key
    nested = find_first(obj, ("is_score", "is_scored", "isScore", "scored"))
    if nested is not None:
        parsed = parse_bool(nested)
        if parsed is not None:
            return parsed, "nested.is_score"
    return None, ""


def _deadline_from(obj: dict[str, Any]) -> int | None:
    for key in ("score_deadline", "scoreDeadline", "deadline", "end_time", "endTime"):
        if key in obj:
            value = to_ms(obj.get(key))
            if value is not None:
                return value
    value = find_first(obj, ("score_deadline", "scoreDeadline"))
    return to_ms(value)


def _schedule_entry(schedule: dict[str, Any], leaf_id: str | None) -> dict[str, Any] | None:
    if not leaf_id:
        return None
    for key in (str(leaf_id), leaf_id):
        entry = schedule.get(key)
        if isinstance(entry, dict):
            return entry
    return None


FINISHED_WORDS = ("已完成", "已提交", "已批改", "待批改", "已签到", "已通过",
                  "已结束", "已参与", "已读", "已看", "完成")
UNFINISHED_WORDS = ("未开始", "进行中", "未完成", "未提交", "待完成",
                    "缺勤", "未签到", "未参与")


def _unfinished_from_status(status: Any) -> bool | None:
    code = to_int(status)
    if code in (1, 2):
        return True
    if code in (3, 4, 5):
        return False
    if isinstance(status, str):
        text = status.strip()
        if not text:
            return None
        if any(word in text for word in FINISHED_WORDS):
            return False
        if any(word in text for word in UNFINISHED_WORDS):
            return True
    return None


def _unfinished_from_progress(progress: dict[str, Any], leaf_type: int | None) -> tuple[bool | None, str]:
    if not isinstance(progress, dict):
        return None, ""
    status_value = None
    for key in ("status", "learn_status", "finish_status"):
        if key in progress:
            status_value = progress.get(key)
            break
    result = _unfinished_from_status(status_value)
    if result is not None:
        return result, "progress.status=%s" % status_value
    done = to_int(progress.get("done"))
    total = to_int(progress.get("total"))
    if leaf_type in (4, 6, 19) and done is not None and total is not None and total > 0:
        if leaf_type == 4:
            return (done <= 0), "progress.done=%s total=%s" % (done, total)
        return (done < total), "progress.done=%s total=%s" % (done, total)
    return None, ""


def _unfinished_from_progress_value(progress: Any,
                                    leaf_type: int | None) -> tuple[bool | None, str]:
    if isinstance(progress, dict):
        return _unfinished_from_progress(progress, leaf_type)
    if isinstance(progress, str):
        result = _unfinished_from_status(progress)
        if result is not None:
            return result, "progress=%s" % progress
        try:
            number = float(progress)
        except Exception:
            return None, ""
    elif isinstance(progress, (int, float)):
        number = float(progress)
    else:
        return None, ""
    if leaf_type == 0:
        return (number < 0.9), "progress=%s" % number
    if leaf_type in (3, 4):
        return (number <= 0), "progress=%s" % number
    if leaf_type == 6:
        return (number <= 0), "progress=%s" % number
    return None, ""


def _unfinished_from_schedule(entry: dict[str, Any] | None,
                              leaf_type: int | None) -> tuple[bool | None, str]:
    if not isinstance(entry, dict):
        return None, ""
    code = to_int(entry.get("status"))
    if code in (1, 2):
        return True, "schedule.status=%s" % code
    if code in (3, 4, 5):
        return False, "schedule.status=%s" % code
    if leaf_type == 4:
        done = to_int(entry.get("done"))
        total = to_int(entry.get("total"))
        if done is not None and total is not None and total > 0:
            return (done <= 0), "schedule.done=%s total=%s" % (done, total)
    if leaf_type == 6:
        done = to_int(entry.get("done"))
        total = to_int(entry.get("total"))
        if done is not None and total is not None and total > 0:
            return (done < total), "schedule.done=%s total=%s" % (done, total)
    return None, ""


def _progress_unfinished(leaf: dict[str, Any], leaf_type: int | None) -> tuple[bool | None, str]:
    return _unfinished_from_progress_value(leaf.get("progress"), leaf_type)


def find_course(client: YktClient, query: str,
                classroom_id: str | None = None) -> Course:
    courses = client.list_courses()
    if not classroom_id and not _norm(query):
        candidates = [
            Course(
                classroom_id=str(row.get("classroom_id") or ""),
                course_id=str(row.get("course_id") or ""),
                name=_norm(row.get("name")),
                class_name=_norm(row.get("class_name")),
                teacher=str(row.get("teacher") or ""),
                term=to_int(row.get("term")) or 0,
            )
            for row in courses
        ]
        raise CourseLookupError(
            "未指定课程；请使用 --course 或 --course-id，或在本地配置中设置 "
            "course_query/course_id", candidates)
    if classroom_id:
        for row in courses:
            if str(row.get("classroom_id") or "") == str(classroom_id):
                return Course(
                    classroom_id=str(row.get("classroom_id") or ""),
                    course_id=str(row.get("course_id") or ""),
                    name=_norm(row.get("name")),
                    class_name=_norm(row.get("class_name")),
                    teacher=str(row.get("teacher") or ""),
                    term=to_int(row.get("term")) or 0,
                )
        raise CourseLookupError("没有找到 classroom_id=%s 的课程" % classroom_id, [])
    query_l = _norm(query).lower()
    matches: list[Course] = []
    for row in courses:
        name = _norm(row.get("name"))
        class_name = _norm(row.get("class_name"))
        if query_l and (query_l in name.lower() or query_l in class_name.lower()):
            matches.append(Course(
                classroom_id=str(row.get("classroom_id") or ""),
                course_id=str(row.get("course_id") or ""),
                name=name,
                class_name=class_name,
                teacher=str(row.get("teacher") or ""),
                term=to_int(row.get("term")) or 0,
            ))
    if not matches:
        raise CourseLookupError("没有找到课程（搜索词: %s）" % query, [])
    exact = [c for c in matches if _norm(c.name).lower() == query_l
             or _norm(c.class_name).lower() == query_l]
    if len(exact) == 1:
        return exact[0]
    if len(matches) == 1:
        return matches[0]
    raise CourseLookupError("课程匹配到 %d 个，请用更完整的名称或 --course-id 选择" % len(matches),
                            matches)


def collect_activities(client: YktClient, classroom_id: str,
                       page_size: int = 200, max_pages: int = 50) -> list[dict[str, Any]]:
    activities: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(max_pages):
        data = client.list_activities(classroom_id, page=page, size=page_size)
        rows = data.get("activities") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows:
            break
        added = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("id") or row.get("courseware_id") or row.get("title"))
            if key in seen:
                continue
            seen.add(key)
            activities.append(row)
            added += 1
        if len(rows) < page_size or added == 0:
            break
    return activities


def collect_topics(client: YktClient, classroom_id: str,
                   page_size: int = 100, max_pages: int = 10) -> list[dict[str, Any]]:
    topics: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(max_pages):
        data = client.list_topics(classroom_id, limit=page_size, offset=page * page_size)
        rows = data.get("results") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows:
            break
        added = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("id") or row.get("topic_id") or row.get("title"))
            if key in seen:
                continue
            seen.add(key)
            topics.append(row)
            added += 1
        count = to_int(data.get("count"))
        if len(rows) < page_size or added == 0:
            break
        if count is not None and len(topics) >= count:
            break
    return topics


def collect_course_data(client: YktClient, course: Course) -> dict[str, Any]:
    classroom = client.get_classroom(course.classroom_id)
    course_id = course.course_id or str(classroom.get("course_id") or "")
    progress = client.get_course_progress(course.classroom_id, course_id)
    sign = str(classroom.get("course_sign") or "")
    schedule_data = client.get_schedule(course.classroom_id, sign) if sign else {}
    activities = collect_activities(client, course.classroom_id)
    topics = collect_topics(client, course.classroom_id)
    return {
        "course": course.to_dict(),
        "classroom": classroom,
        "course_id": course_id,
        "progress": progress,
        "schedule": schedule_data.get("leaf_schedules") or {},
        "activities": activities,
        "topics": topics,
        "fetched_at": int(time.time()),
    }


def _leaf_to_item(leaf: dict[str, Any], schedule: dict[str, Any]) -> TaskItem:
    leaf_type = _leaf_type(leaf)
    kind = _kind_from_leaf_type(leaf_type)
    leaf_id = str(leaf.get("id") or leaf.get("leaf_id") or leaf.get("name") or "")
    progress = leaf.get("progress") if isinstance(leaf.get("progress"), dict) else {}
    scored, score_field = _scored_from(leaf)
    unfinished = None
    unfinished_ev = ""
    entry = _schedule_entry(schedule, leaf_id)
    if entry is not None:
        unfinished, unfinished_ev = _unfinished_from_schedule(entry, leaf_type)
    if unfinished is None:
        unfinished, unfinished_ev = _progress_unfinished(leaf, leaf_type)
    status = ""
    if entry is not None:
        status = str(entry.get("status") if entry.get("status") is not None else "")
    if not status and isinstance(progress, dict):
        status = str(progress.get("status") if progress.get("status") is not None else "")
    deadline = _deadline_from(leaf)
    if deadline is None and entry is not None:
        deadline = _deadline_from(entry)
    evidence = []
    if score_field:
        evidence.append("leaf.%s" % score_field)
    return TaskItem(
        id="leaf:%s" % leaf_id,
        title=_norm(leaf.get("name") or leaf.get("title") or ""),
        kind=kind,
        type_source="leaf_type=%s" % leaf_type if leaf_type is not None else "",
        leaf_type=leaf_type,
        unfinished=unfinished,
        scored=scored,
        deadline_ms=deadline,
        status=status,
        locked=parse_bool(leaf.get("is_locked")) or False,
        leaf_id=leaf_id or None,
        sources=["progress"],
        score_evidence=evidence,
        unfinished_evidence=unfinished_ev,
        extra={"is_show": leaf.get("is_show"), "order": leaf.get("order"),
               "progress": progress},
    )


def _activity_content(activity: dict[str, Any]) -> dict[str, Any]:
    return _content_dict(activity.get("content"))


def _activity_to_item(activity: dict[str, Any]) -> TaskItem:
    content = _activity_content(activity)
    combined = dict(activity)
    if content:
        combined["content"] = content
    leaf_type = _leaf_type(content) if content else None
    if leaf_type is None:
        leaf_type = to_int(find_first(activity, ("leaf_type_id", "leaf_type")))
    kind = _kind_from_leaf_type(leaf_type)
    leaf_id = find_first(content, ("leaf_id", "leafId", "id"))
    if leaf_id is None:
        leaf_id = find_first(activity, ("leaf_id", "leafId"))
    activity_id = str(activity.get("id") or "")
    courseware_id = str(activity.get("courseware_id") or content.get("courseware_id") or "")
    scored, score_field = _scored_from(activity)
    if scored is None and content:
        scored, score_field = _scored_from(content)
    unfinished = None
    unfinished_ev = ""
    if "is_finished" in activity:
        parsed = parse_bool(activity.get("is_finished"))
        if parsed is not None:
            unfinished = not parsed
            unfinished_ev = "activity.is_finished"
    if unfinished is None and content and "is_finished" in content:
        parsed = parse_bool(content.get("is_finished"))
        if parsed is not None:
            unfinished = not parsed
            unfinished_ev = "content.is_finished"
    deadline = _deadline_from(activity)
    if deadline is None and content:
        deadline = _deadline_from(content)
    status = ""
    if "status" in activity:
        status = str(activity.get("status"))
    elif "status" in content:
        status = str(content.get("status"))
    evidence = []
    if score_field:
        evidence.append("activity.%s" % score_field)
    return TaskItem(
        id="activity:%s" % (activity_id or courseware_id or leaf_id or activity.get("title")),
        title=_norm(activity.get("title") or content.get("title") or content.get("name") or ""),
        kind=kind,
        type_source="activity.leaf_type=%s" % leaf_type if leaf_type is not None else "",
        leaf_type=leaf_type,
        unfinished=unfinished,
        scored=scored,
        deadline_ms=deadline,
        status=status,
        leaf_id=str(leaf_id) if leaf_id is not None else None,
        activity_id=activity_id or None,
        courseware_id=courseware_id or None,
        sources=["activity"],
        score_evidence=evidence,
        unfinished_evidence=unfinished_ev,
        extra={"activity_type": activity.get("type"),
               "attend_status": activity.get("attend_status")},
    )


def build_items(snapshot: dict[str, Any]) -> list[TaskItem]:
    leaves = _collect_candidates(snapshot.get("progress"))
    schedule = snapshot.get("schedule") if isinstance(snapshot.get("schedule"), dict) else {}
    items: dict[str, TaskItem] = {}
    for leaf in leaves:
        item = _leaf_to_item(leaf, schedule)
        if item.leaf_id:
            items["leaf:%s" % item.leaf_id] = item
    leftover: list[TaskItem] = []
    for activity in snapshot.get("activities") or []:
        if not isinstance(activity, dict):
            continue
        item = _activity_to_item(activity)
        leaf_key = "leaf:%s" % item.leaf_id if item.leaf_id else None
        if leaf_key and leaf_key in items:
            target = items[leaf_key]
            if "activity" not in target.sources:
                target.sources.append("activity")
            if target.kind == "unknown" and item.kind != "unknown":
                target.kind = item.kind
                target.type_source = item.type_source
            if target.scored is None and item.scored is not None:
                target.scored = item.scored
                target.score_evidence.extend(item.score_evidence)
            if target.unfinished is None and item.unfinished is not None:
                target.unfinished = item.unfinished
                target.unfinished_evidence = item.unfinished_evidence
            if target.deadline_ms is None and item.deadline_ms is not None:
                target.deadline_ms = item.deadline_ms
            if not target.activity_id and item.activity_id:
                target.activity_id = item.activity_id
            if not target.courseware_id and item.courseware_id:
                target.courseware_id = item.courseware_id
            continue
        leftover.append(item)
    by_title: dict[str, TaskItem] = {}
    for item in items.values():
        key = _norm(item.title).lower()
        if key and key not in by_title:
            by_title[key] = item
    for item in leftover:
        key = _norm(item.title).lower()
        target = by_title.get(key)
        if target is not None and target.kind in ("unknown", item.kind) and item.kind != "unknown":
            target.sources.append("activity")
            if target.scored is None:
                target.scored = item.scored
            if target.unfinished is None:
                target.unfinished = item.unfinished
            if target.deadline_ms is None:
                target.deadline_ms = item.deadline_ms
            if target.activity_id is None:
                target.activity_id = item.activity_id
            if target.leaf_id is None and item.leaf_id:
                target.leaf_id = item.leaf_id
            continue
        items[item.id] = item
    return list(items.values())


def filter_items(items: list[TaskItem], config: dict[str, Any],
                 include_unknown_score: bool = False) -> list[TaskItem]:
    filt = config.get("task_filter") or {}
    types = set(filt.get("types") or ["exam", "discussion", "homework"])
    result = []
    for item in items:
        if item.kind not in types:
            continue
        if filt.get("unfinished") and item.unfinished is not True:
            continue
        if filt.get("scored_only"):
            if item.scored is True:
                pass
            elif include_unknown_score and item.scored is None:
                pass
            else:
                continue
        result.append(item)
    result.sort(key=lambda x: (x.deadline_ms is None, x.deadline_ms or 0,
                               x.kind, x.title))
    return result


def summarize(items: list[TaskItem]) -> dict[str, Any]:
    by_kind: dict[str, int] = {}
    for item in items:
        by_kind[item.kind] = by_kind.get(item.kind, 0) + 1
    return {
        "total": len(items),
        "by_kind": by_kind,
        "unfinished_true": sum(1 for i in items if i.unfinished is True),
        "unfinished_unknown": sum(1 for i in items if i.unfinished is None),
        "scored_true": sum(1 for i in items if i.scored is True),
        "scored_unknown": sum(1 for i in items if i.scored is None),
    }


def snapshot_summary(snapshot: dict[str, Any]) -> dict[str, Any]:
    leaves = _collect_candidates(snapshot.get("progress"))
    activities = snapshot.get("activities") or []
    leaf_types: dict[str, int] = {}
    for leaf in leaves:
        t = str(_leaf_type(leaf))
        leaf_types[t] = leaf_types.get(t, 0) + 1
    activity_types: dict[str, int] = {}
    activity_finished: dict[str, int] = {}
    for activity in activities:
        if not isinstance(activity, dict):
            continue
        t = str(activity.get("type"))
        activity_types[t] = activity_types.get(t, 0) + 1
        f = str(activity.get("is_finished"))
        activity_finished[f] = activity_finished.get(f, 0) + 1
    items = build_items(snapshot)
    return {
        "leaf_count": len(leaves),
        "leaf_types": leaf_types,
        "activity_count": len(activities),
        "activity_types": activity_types,
        "activity_finished": activity_finished,
        "items": summarize(items),
        "topics": len(snapshot.get("topics") or []),
    }


def find_keyword_records(snapshot: dict[str, Any], keyword: str) -> dict[str, Any]:
    needle = keyword.lower()
    leaves = []
    for leaf in _collect_candidates(snapshot.get("progress")):
        title = _norm(leaf.get("name") or leaf.get("title") or "")
        if needle in title.lower():
            leaves.append({
                "title": title,
                "leaf_id": leaf.get("id") or leaf.get("leaf_id"),
                "leaf_type": _leaf_type(leaf),
                "is_score": leaf.get("is_score"),
                "score_deadline": leaf.get("score_deadline"),
                "is_locked": leaf.get("is_locked"),
                "progress": leaf.get("progress"),
                "keys": sorted(str(k) for k in leaf.keys()),
            })
    activities = []
    for activity in snapshot.get("activities") or []:
        title = _norm(activity.get("title") or "")
        if needle in title.lower():
            activities.append({
                "id": activity.get("id"),
                "title": title,
                "type": activity.get("type"),
                "is_finished": activity.get("is_finished"),
                "courseware_id": activity.get("courseware_id"),
                "content": activity.get("content"),
                "keys": sorted(str(k) for k in activity.keys()),
            })
    return {"leaf": leaves, "activity": activities}


def write_snapshot(data_dir: Path, prefix: str, snapshot: dict[str, Any]) -> Path:
    target_dir = data_dir / "snapshots"
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    path = target_dir / ("%s_%s.json" % (prefix, stamp))
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
