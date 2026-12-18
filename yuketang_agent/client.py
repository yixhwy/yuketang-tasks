from __future__ import annotations

import json
import logging
import random
import time
from typing import Any
from urllib.parse import quote

import requests

from .config import REGIONS

log = logging.getLogger("yuketang_agent")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


class YktError(RuntimeError):
    def __init__(self, message: str, code: Any = None, status: int | None = None,
                 family: str = "code", retryable: bool = False,
                 next_action: str = ""):
        super().__init__(message)
        self.code = code
        self.status = status
        self.family = family
        self.retryable = retryable
        self.next_action = next_action


def error_family(payload: Any) -> str:
    if not isinstance(payload, dict):
        return "code"
    if isinstance(payload.get("success"), bool):
        return "success"
    if "errcode" in payload:
        return "errcode"
    return "code"


def read_status(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "code": None, "family": "code",
                "message": "响应不是 JSON 对象"}
    family = error_family(payload)
    if family == "success":
        ok = payload.get("success") is True
        code = payload.get("error_code", payload.get("sub_code"))
        msg = payload.get("msg") or ""
    elif family == "errcode":
        code = payload.get("errcode")
        ok = code in (0, "0")
        msg = payload.get("errmsg") or payload.get("msg") or ""
    elif "code" in payload:
        code = payload.get("code")
        ok = code in (0, "0")
        msg = payload.get("msg") or ""
    elif "data" in payload:
        code = None
        ok = True
        msg = ""
    else:
        code = None
        ok = False
        msg = "响应缺少业务状态字段"
    return {"ok": ok, "code": code, "family": family, "message": str(msg)}


def _classify(code: Any, message: str) -> dict[str, Any]:
    try:
        n = int(code) if code is not None else None
    except Exception:
        n = None
    if n in (50000, 401002, 10005):
        return {"retryable": False, "next_action": "login",
                "message": message or "会话无效"}
    if n == 40000:
        return {"retryable": False, "next_action": "send xtbz: ykt header",
                "message": message or "请求缺少 xtbz"}
    if n == 80005:
        return {"retryable": False, "next_action": "use xtbz: ykt on /mooc-api",
                "message": message or "xtbz 不匹配"}
    if n == 80019:
        return {"retryable": False, "next_action": "use course progress endpoint",
                "message": message or "接口已失效"}
    if n in (20009, 20007):
        return {"retryable": False, "next_action": "resource not readable",
                "message": message or "无权读取"}
    return {"retryable": False, "next_action": "", "message": message}


class YktClient:
    def __init__(self, region: str, sessionid: str, base_url: str | None = None,
                 timeout: float = 20.0, delay: float = 0.8,
                 session: requests.Session | None = None):
        if region not in REGIONS:
            raise YktError("未知区域: %s" % region)
        if not isinstance(sessionid, str) or not sessionid:
            raise YktError("缺少 sessionid，请先登录", next_action="login")
        self.region = region
        self.base_url = (base_url or ("https://" + REGIONS[region])).rstrip("/")
        self.sessionid = sessionid
        self.timeout = timeout
        self.delay = float(delay)
        self.http = session or requests.Session()

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json, text/plain, */*",
            "Cookie": "sessionid=%s" % self.sessionid,
            "User-Agent": UA,
            "xtbz": "ykt",
        }

    def call(self, method: str, path: str, query: dict[str, Any] | None = None,
             body: Any = None, timeout: float | None = None,
             retries: int = 2) -> dict[str, Any]:
        url = self.base_url + path
        headers = self._headers()
        if body is not None:
            headers["Content-Type"] = "application/json"
        params = {k: v for k, v in (query or {}).items() if v is not None}
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            try:
                resp = self.http.request(
                    method, url, headers=headers, params=params,
                    json=body if body is not None else None,
                    timeout=timeout or self.timeout)
            except requests.RequestException as exc:
                last_error = exc
                if attempt < retries:
                    time.sleep(min(1.0 + attempt, 3.0) + random.random() * 0.2)
                    continue
                raise YktError("网络请求失败: %s" % type(exc).__name__,
                               retryable=True, next_action="retry") from exc
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt < retries:
                    time.sleep(min(1.0 + attempt, 3.0) + random.random() * 0.2)
                    continue
                detail = ""
                try:
                    detail = resp.text[:200]
                except Exception:
                    pass
                raise YktError("HTTP %s %s" % (resp.status_code, detail),
                               status=resp.status_code,
                               retryable=resp.status_code == 429 or resp.status_code >= 500,
                               next_action="retry")
            if resp.status_code >= 400:
                detail = ""
                try:
                    detail = resp.text[:200]
                except Exception:
                    pass
                raise YktError("HTTP %s %s" % (resp.status_code, detail),
                               status=resp.status_code,
                               next_action="login" if resp.status_code in (401, 403) else "")
            text = resp.text
            if not text:
                raise YktError("空响应", status=resp.status_code, retryable=True,
                               next_action="retry")
            try:
                payload = json.loads(text)
            except ValueError:
                raise YktError("响应不是 JSON", status=resp.status_code)
            status = read_status(payload)
            if not status["ok"]:
                info = _classify(status["code"], status["message"])
                raise YktError(status["message"] or "业务错误 %s" % status["code"],
                               code=status["code"], status=resp.status_code,
                               family=status["family"], retryable=info["retryable"],
                               next_action=info["next_action"])
            if self.delay:
                time.sleep(self.delay)
            return payload
        raise YktError("网络请求失败: %s" % last_error, retryable=True,
                       next_action="retry")

    def data(self, path: str, query: dict[str, Any] | None = None,
             body: Any = None, timeout: float | None = None,
             retries: int = 2) -> Any:
        payload = self.call("GET", path, query=query, body=body,
                            timeout=timeout, retries=retries)
        if not isinstance(payload, dict) or "data" not in payload:
            raise YktError("响应缺少 data 字段", next_action="report schema change")
        return payload["data"]

    def verify(self) -> dict[str, Any]:
        data = self.data("/api/v3/user/basic-info")
        return data if isinstance(data, dict) else {}

    def list_courses(self) -> list[dict[str, Any]]:
        data = self.data("/v2/api/web/courses/list", query={"identity": 2})
        items = data.get("list") if isinstance(data, dict) else None
        courses = []
        for raw in items or []:
            if not isinstance(raw, dict):
                continue
            course = raw.get("course") if isinstance(raw.get("course"), dict) else {}
            teacher = raw.get("teacher") if isinstance(raw.get("teacher"), dict) else {}
            courses.append({
                "classroom_id": str(raw.get("classroom_id") or ""),
                "course_id": str(course.get("id") or ""),
                "name": str(course.get("name") or raw.get("name") or ""),
                "class_name": str(raw.get("name") or ""),
                "teacher": str(teacher.get("name") or ""),
                "term": raw.get("term") or 0,
                "raw": raw,
            })
        return courses

    def get_classroom(self, classroom_id: str) -> dict[str, Any]:
        data = self.data("/v2/api/web/classrooms/%s" % quote(str(classroom_id)),
                         query={"role": 5})
        return data if isinstance(data, dict) else {}

    def get_course_progress(self, classroom_id: str, course_id: str) -> dict[str, Any]:
        data = self.data("/c27/online_courseware/schedule/course/progress/",
                         query={"classroom_id": classroom_id, "course_id": course_id})
        return data if isinstance(data, dict) else {}

    def list_activities(self, classroom_id: str, page: int = 0,
                        size: int = 200) -> dict[str, Any]:
        data = self.data("/v2/api/web/logs/learn/%s" % quote(str(classroom_id)),
                         query={"actype": -1, "page": page, "offset": size,
                                "sort": -1})
        return data if isinstance(data, dict) else {}

    def get_schedule(self, classroom_id: str, sign: str) -> dict[str, Any]:
        data = self.data("/mooc-api/v1/lms/learn/course/schedule",
                         query={"cid": classroom_id, "classroom_id": classroom_id,
                                "sign": sign, "is_h5": "true"})
        return data if isinstance(data, dict) else {}

    def list_topics(self, classroom_id: str, limit: int = 100,
                    offset: int = 0) -> dict[str, Any]:
        data = self.data("/v/discussion/v2/topics/",
                         query={"cid": classroom_id, "limit": limit,
                                "offset": offset})
        return data if isinstance(data, dict) else {}

    def list_announcements(self, classroom_id: str, limit: int = 20,
                           offset: int = 0) -> dict[str, Any]:
        data = self.data("/v/discussion/v2/announcements/",
                         query={"cid": classroom_id, "limit": limit,
                                "offset": offset, "type": 9})
        return data if isinstance(data, dict) else {}
