import json
import unittest

from yuketang_agent.client import YktClient, YktError, read_status
from yuketang_agent.config import DEFAULT_CONFIG, deep_merge
from yuketang_agent.tasks import (
    build_items,
    filter_items,
    find_course,
    parse_bool,
    to_ms,
    _collect_candidates,
    _kind_from_leaf_type,
    CourseLookupError,
)


class FakeResponse:
    def __init__(self, status=200, text="", payload=None):
        self.status_code = status
        self.text = text if text else json.dumps(payload or {}, ensure_ascii=False)


class FakeHttp:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0) if self.responses else FakeResponse(
            200, payload={"code": 0, "data": {}})


class FakeCourseClient:
    def __init__(self, rows):
        self.rows = rows

    def list_courses(self):
        return self.rows


class CoreTests(unittest.TestCase):
    def test_config_merge(self):
        cfg = deep_merge(DEFAULT_CONFIG, {"region": "standard", "task_filter": {"scored_only": False}})
        self.assertEqual(cfg["region"], "standard")
        self.assertEqual(cfg["course_query"], "")
        self.assertTrue(cfg["task_filter"]["unfinished"])
        self.assertFalse(cfg["task_filter"]["scored_only"])
        self.assertEqual(cfg["deepseek"]["models"], ["deepseek-chat"])
        self.assertNotIn("api_key", cfg["deepseek"])

    def test_status_families(self):
        self.assertTrue(read_status({"code": 0, "data": {}})["ok"])
        self.assertFalse(read_status({"code": 50000, "msg": "need login"})["ok"])
        self.assertTrue(read_status({"success": True, "data": {}})["ok"])
        self.assertFalse(read_status({"success": False, "error_code": 1})["ok"])
        self.assertTrue(read_status({"errcode": 0, "data": {}})["ok"])
        self.assertFalse(read_status({"errcode": 40000})["ok"])

    def test_client_call_and_error(self):
        http = FakeHttp(FakeResponse(200, payload={"code": 0, "data": {"x": 1}}))
        client = YktClient("standard", "sessionid123", delay=0, session=http)
        self.assertEqual(client.data("/x"), {"x": 1})
        self.assertEqual(http.calls[0][0], "GET")
        self.assertTrue(http.calls[0][1].endswith("/x"))
        self.assertIn("Cookie", http.calls[0][2]["headers"])

        http = FakeHttp(FakeResponse(200, text=json.dumps({"code": 50000, "msg": "登录失效"})))
        client = YktClient("standard", "sessionid123", delay=0, session=http)
        with self.assertRaises(YktError) as ctx:
            client.verify()
        self.assertEqual(ctx.exception.next_action, "login")

    def test_helpers(self):
        self.assertIsNone(parse_bool("maybe"))
        self.assertTrue(parse_bool("1"))
        self.assertFalse(parse_bool("false"))
        self.assertEqual(to_ms(1_700_000_000_000), 1_700_000_000_000)
        self.assertEqual(to_ms(1_700_000_000), 1_700_000_000_000)
        self.assertIsNone(to_ms(123))
        self.assertEqual(_kind_from_leaf_type(4), "discussion")
        self.assertEqual(_kind_from_leaf_type(5), "exam")
        self.assertEqual(_kind_from_leaf_type(6), "homework")
        self.assertEqual(_kind_from_leaf_type(19), "homework")
        self.assertEqual(_kind_from_leaf_type(99), "unknown")

    def test_collect_nested_leaves(self):
        data = {"course_progress": [
            {"section_leaf_list": [
                {"id": 1, "name": "a", "leaf_type": 4},
                {"id": 2, "name": "b", "leaf_type": 5,
                 "section_leaf_list": [{"id": 3, "name": "c", "leaf_type": 6}]},
            ]}
        ]}
        leaves = _collect_candidates(data)
        self.assertEqual({x["id"] for x in leaves}, {1, 2, 3})

    def test_find_course(self):
        rows = [
            {"classroom_id": "1", "course_id": "10", "name": "Introduction to Testing",
             "class_name": "Class 1", "teacher": "T", "term": 1},
            {"classroom_id": "2", "course_id": "20", "name": "Applied Methods",
             "class_name": "Class 2", "teacher": "M", "term": 1},
        ]
        course = find_course(FakeCourseClient(rows), "Introduction to Testing")
        self.assertEqual(course.classroom_id, "1")
        with self.assertRaises(CourseLookupError):
            find_course(FakeCourseClient(rows), "不存在")
        with self.assertRaises(CourseLookupError):
            find_course(FakeCourseClient(rows), "")

    def test_build_and_filter_items(self):
        now = 1_700_000_000_000
        snapshot = {
            "progress": {"course_progress": [
                {"section_leaf_list": [
                    {"id": "101", "name": "Exam A", "leaf_type": 5,
                     "is_score": True, "score_deadline": now,
                     "progress": {"status": "1"}, "is_locked": False},
                    {"id": "102", "name": "Discussion A", "leaf_type": 4,
                     "is_score": True, "progress": {"status": "1"}},
                    {"id": "105", "name": "Discussion B",
                     "leaf_type": 4, "is_score": True, "progress": {"status": "1"}},
                    {"id": "103", "name": " unscored work ", "leaf_type": 6,
                     "is_score": False, "progress": {"status": "1"}},
                    {"id": "104", "name": "video", "leaf_type": 0,
                     "is_score": True, "progress": {"status": "1"}},
                ]}
            ]},
            "schedule": {
                "101": {"status": 1},
                "102": {"status": 1},
                "105": {"status": 1},
            },
            "activities": [
                {"id": "a1", "title": "Exam A", "type": 14,
                 "is_finished": False, "courseware_id": "101",
                 "content": {"leaf_type_id": 5, "is_score": True, "leaf_id": "101"}},
                {"id": "a2", "title": "Discussion B",
                 "type": 14, "is_finished": False, "courseware_id": "105",
                 "content": {"leaf_type_id": 4, "is_score": True, "leaf_id": "105"}},
            ],
            "topics": [],
        }
        items = build_items(snapshot)
        by_title = {x.title: x for x in items}
        self.assertEqual(by_title["Exam A"].kind, "exam")
        self.assertEqual(by_title["Exam A"].scored, True)
        self.assertEqual(by_title["Exam A"].unfinished, True)
        self.assertIn("activity", by_title["Exam A"].sources)
        self.assertEqual(by_title["Discussion A"].kind, "discussion")
        self.assertEqual(by_title["Discussion B"].kind, "discussion")
        cfg = deep_merge(DEFAULT_CONFIG, {})
        targets = filter_items(items, cfg)
        self.assertEqual({x.title for x in targets},
                         {"Exam A", "Discussion A", "Discussion B"})


if __name__ == "__main__":
    unittest.main()
