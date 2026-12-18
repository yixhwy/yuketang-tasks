from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

from .attachments import extract_attachment_text
from .client import UA, YktClient, YktError, read_status
from .deepseek import DeepSeekClient
from .tasks import (
    _collect_candidates,
    _unfinished_from_progress_value,
    format_ms,
    strip_html_text,
    to_int,
    to_ms,
)

log = logging.getLogger("yuketang_agent")
BEIJING = timezone(timedelta(hours=8))


class ActionError(RuntimeError):
    pass


def _now_ms() -> int:
    return int(time.time() * 1000)


class ClassroomClient:
    def __init__(self, base_url: str, sessionid: str, classroom_id: str,
                 sku_id: Any = None, uv_id: Any = None,
                 course_sign: str = ""):
        self.base_url = base_url.rstrip("/")
        self.sessionid = sessionid
        self.classroom_id = str(classroom_id)
        self.sku_id = str(sku_id or "")
        self.uv_id = str(uv_id or "")
        self.course_sign = str(course_sign or "")
        self.session = requests.Session()
        host = urlparse(self.base_url).hostname or "www.yuketang.cn"
        self.session.cookies.set("sessionid", sessionid, domain=host, path="/")
        self.csrf = ""

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "User-Agent": UA,
            "xtbz": "ykt",
            "classroom-id": self.classroom_id,
            "X-Client": "web",
        }
        if self.csrf:
            headers["X-Csrftoken"] = self.csrf
        if extra:
            headers.update(extra)
        return headers

    def bootstrap(self) -> None:
        try:
            response = self.session.get(
                self.base_url + "/v/course_meta/user_info",
                headers=self._headers(), timeout=20)
        except requests.RequestException as exc:
            raise ActionError("获取 CSRF 失败: %s" % type(exc).__name__) from exc
        if response.status_code >= 400:
            raise ActionError("获取 CSRF 失败: HTTP %s" % response.status_code)
        csrf = None
        try:
            csrf = self.session.cookies.get("csrftoken")
        except Exception:
            csrf = None
        if not csrf:
            header = response.headers.get("Set-Cookie") or ""
            match = re.search(r"(?:^|[;,]\s*)csrftoken=([^;]+)", header)
            if match:
                csrf = match.group(1)
        if not csrf:
            raise ActionError("登录会话没有返回 csrftoken，无法提交讨论")
        self.csrf = str(csrf)

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        headers = self._headers(kwargs.pop("headers", None))
        try:
            response = self.session.request(
                method, self.base_url + path, headers=headers,
                timeout=kwargs.pop("timeout", 30), **kwargs)
        except requests.RequestException as exc:
            raise ActionError("讨论接口请求失败: %s" % type(exc).__name__) from exc
        if response.status_code >= 400:
            raise ActionError("讨论接口 HTTP %s: %s" % (
                response.status_code, response.text[:200]))
        try:
            body = response.json()
        except ValueError as exc:
            raise ActionError("讨论接口响应不是 JSON") from exc
        status = read_status(body)
        if not status["ok"]:
            raise ActionError("讨论接口返回错误: %s" % (
                status["message"] or status["code"]))
        return body if isinstance(body, dict) else {}

    def get_leaf_info(self, leaf_id: str) -> dict[str, Any]:
        body = self._request(
            "GET",
            "/mooc-api/v1/lms/learn/leaf_info/%s/%s/" % (
                quote(self.classroom_id), quote(str(leaf_id))))
        data = body.get("data")
        if not isinstance(data, dict):
            raise ActionError("leaf_info 响应缺少 data")
        return data

    def get_topic(self, leaf_id: str, leaf_type: int) -> dict[str, Any]:
        params = {
            "_date": _now_ms(),
            "term": "latest",
            "classroom_id": self.classroom_id,
            "sku_id": self.sku_id,
            "leaf_id": str(leaf_id),
            "topic_type": str(leaf_type),
            "channel": "xt",
        }
        if self.uv_id:
            params["uv_id"] = self.uv_id
        body = self._request(
            "GET", "/v/discussion/v2/unit/discussion/", params=params)
        data = body.get("data")
        if not isinstance(data, dict):
            raise ActionError("讨论主题响应缺少 data")
        return data

    def post_comment(self, leaf_id: str, leaf_type: int, topic_id: Any,
                     to_user: Any, text: str) -> dict[str, Any]:
        params = {"term": "latest"}
        if self.uv_id:
            params["uv_id"] = self.uv_id
        payload = {
            "to_user": to_user,
            "topic_id": topic_id,
            "content": {"text": text, "upload_images": [], "accessory_list": []},
            "anchor": 0,
        }
        referer = "%s/v2/web/studentLog/%s" % (self.base_url, self.classroom_id)
        return self._request(
            "POST", "/v/discussion/v2/comment/",
            params=params, json=payload,
            headers={"Referer": referer, "Origin": self.base_url,
                     "xt-agent": "web"})

    def get_exercise_list(self, leaf_type_id: Any, sku_id: Any,
                          uv_id: Any) -> dict[str, Any]:
        params = {"term": "latest"}
        if uv_id:
            params["uv_id"] = str(uv_id)
        body = self._request(
            "GET",
            "/mooc-api/v1/lms/exercise/get_exercise_list/%s/%s/" % (
                quote(str(leaf_type_id)), quote(str(sku_id))),
            params=params)
        data = body.get("data")
        if not isinstance(data, dict):
            raise ActionError("exercise_list 响应缺少 data")
        return data

    def problem_apply(self, problem_id: Any, answer: Any,
                      uv_id: Any) -> dict[str, Any]:
        params = {"term": "latest"}
        if uv_id:
            params["uv_id"] = str(uv_id)
        classroom_value = int(self.classroom_id) if self.classroom_id.isdigit() else self.classroom_id
        payload = {
            "classroom_id": classroom_value,
            "problem_id": problem_id,
            "answer": answer,
        }
        referer = "%s/v2/web/studentLog/%s" % (self.base_url, self.classroom_id)
        return self._request(
            "POST", "/mooc-api/v1/lms/exercise/problem_apply/",
            params=params, json=payload,
            headers={"Referer": referer, "Origin": self.base_url,
                     "xt-agent": "web"})


def _score_proportion(leaf_info: dict[str, Any]) -> float | None:
    content = leaf_info.get("content_info") if isinstance(leaf_info.get("content_info"), dict) else {}
    evaluation = content.get("score_evaluation") if isinstance(content.get("score_evaluation"), dict) else {}
    proportion = evaluation.get("score_proportion") if isinstance(evaluation.get("score_proportion"), dict) else {}
    try:
        return float(proportion.get("proportion"))
    except Exception:
        return None


def _positive_limit(obj: dict[str, Any]) -> int:
    for key in ("limit", "time_limit", "timeLimit", "duration_limit"):
        value = obj.get(key)
        number = to_int(value)
        if number and number > 0:
            return number
    return 0


def _completion_policy(cfg: dict[str, Any]) -> dict[str, Any]:
    policy = cfg.get("completion")
    return policy if isinstance(policy, dict) else {}


def _ensure_kind_allowed(cfg: dict[str, Any], kind: str) -> None:
    allowed = _completion_policy(cfg).get("allowed_kinds")
    if not isinstance(allowed, list):
        allowed = ["discussion", "homework"]
    if kind not in allowed:
        raise ActionError(
            "当前配置不允许自动完成 %s 任务；请检查 completion.allowed_kinds" % kind)


def _skip_expired(cfg: dict[str, Any]) -> bool:
    return bool(_completion_policy(cfg).get("skip_expired", True))


def _skip_timed(cfg: dict[str, Any]) -> bool:
    return bool(_completion_policy(cfg).get("skip_timed", True))


def complete_discussion(cfg: dict[str, Any], data_dir: Path,
                        course: Any, classroom: dict[str, Any],
                        sessionid: str, base_url: str, leaf_id: str,
                        do_submit: bool = False, model: str | None = None,
                        yes: bool = False) -> dict[str, Any]:
    leaf_id = str(leaf_id)
    cid = str(course.classroom_id)
    _ensure_kind_allowed(cfg, "discussion")
    api = ClassroomClient(
        base_url=base_url,
        sessionid=sessionid,
        classroom_id=cid,
        sku_id=classroom.get("free_sku_id") or classroom.get("sku_id"),
        uv_id=classroom.get("uv_id") or classroom.get("university_id"),
        course_sign=str(classroom.get("course_sign") or ""),
    )
    api.bootstrap()
    leaf_info = api.get_leaf_info(leaf_id)
    leaf_type = to_int(leaf_info.get("leaf_type"))
    if leaf_type != 4:
        raise ActionError("这不是讨论任务: leaf_type=%s" % leaf_type)
    if leaf_info.get("is_score") is not True:
        raise ActionError("该讨论没有标记为计分任务")
    proportion = _score_proportion(leaf_info)
    if proportion is not None and proportion <= 0:
        raise ActionError("该讨论的计分权重为 0")
    deadline = to_ms(leaf_info.get("score_deadline"))
    if deadline is not None and deadline < _now_ms() and _skip_expired(cfg):
        raise ActionError("该讨论已过截止时间: %s" % format_ms(deadline))
    content = leaf_info.get("content_info") if isinstance(leaf_info.get("content_info"), dict) else {}
    if (_positive_limit(leaf_info) or _positive_limit(content)) and _skip_timed(cfg):
        raise ActionError("该讨论存在时限字段，按当前配置跳过")
    course_id = str(classroom.get("course_id") or getattr(course, "course_id", "") or "")
    if course_id:
        try:
            progress_client = YktClient(
                cfg["region"], sessionid, base_url=base_url,
                delay=float(cfg.get("request_delay_seconds", 0.8)))
            progress_data = progress_client.get_course_progress(cid, course_id)
            progress_leaf = None
            for leaf in _collect_candidates(progress_data):
                if str(leaf.get("id") or leaf.get("leaf_id")) == leaf_id:
                    progress_leaf = leaf
                    break
            if progress_leaf is not None:
                done, evidence = _unfinished_from_progress_value(
                    progress_leaf.get("progress"), leaf_type)
                if done is False:
                    print("该讨论在课程进度中已完成（%s），跳过。" % evidence, flush=True)
                    return {"status": "already_completed", "leaf_id": leaf_id,
                            "evidence": evidence}
        except Exception as exc:
            raise ActionError("无法确认该讨论是否已完成，停止提交: %s: %s" % (
                type(exc).__name__, exc)) from exc
    topic = api.get_topic(leaf_id, leaf_type)
    user_comment_num = to_int(topic.get("user_comment_num")) or 0
    if user_comment_num > 0:
        print("该讨论已有本人评论（user_comment_num=%s），跳过。" % user_comment_num)
        return {"status": "already_commented", "leaf_id": leaf_id, "topic_id": topic.get("id")}
    topic_content = topic.get("content") if isinstance(topic.get("content"), dict) else {}
    attachments = topic_content.get("accessory_list") or content.get("download") or []
    prompt_text = strip_html_text(content.get("context"))
    if not prompt_text and isinstance(topic_content.get("text"), str):
        prompt_text = strip_html_text(topic_content.get("text"))
    print("讨论: %s (leaf_id=%s, topic_id=%s)" % (
        leaf_info.get("name"), leaf_id, topic.get("id")), flush=True)
    print("题面: %s" % prompt_text, flush=True)
    attachment_text = extract_attachment_text(attachments)
    if attachment_text:
        prompt_text = (prompt_text + "\n\n" + attachment_text).strip()
    if not prompt_text:
        raise ActionError("没有找到可用的讨论题面")
    pdf_only_hint = any(w in prompt_text.lower() for w in ("pdf attachment", "attachment"))
    if attachments and not attachment_text and pdf_only_hint:
        raise ActionError("讨论附件没有可提取的文本，无法生成可靠的回答")
    ds = DeepSeekClient(cfg)
    if not ds.available():
        raise ActionError("未配置 API key，无法生成回答；请在 .env 或环境变量中设置 DEEPSEEK_API_KEY")
    answer = ds.answer_discussion(
        prompt_text, title=str(leaf_info.get("name") or ""),
        course=str(getattr(course, "name", "") or ""), model=model)
    print("模型回答:\n%s" % answer, flush=True)
    record: dict[str, Any] = {
        "kind": "discussion",
        "leaf_id": leaf_id,
        "topic_id": topic.get("id"),
        "answer_source": "model_api",
        "submitted": False,
        "status": "dry-run",
    }
    if not do_submit:
        print("未提交（dry-run）；本工具不保存答题记录。", flush=True)
        return record
    if not yes:
        reply = input("确认把以上回答提交到讨论？[y/N] ").strip().lower()
        if reply not in ("y", "yes", "是"):
            print("已取消提交。", flush=True)
            record["status"] = "cancelled"
            return record
    to_user = leaf_info.get("user_id")
    response = api.post_comment(leaf_id, leaf_type, topic.get("id"), to_user, answer)
    print("提交响应: " + json.dumps(response, ensure_ascii=False)[:1200], flush=True)
    record["submitted"] = True
    record["status"] = "submitted"
    record["response"] = response
    # Verify via topic status. If the API updates asynchronously, report what we see.
    try:
        after = api.get_topic(leaf_id, leaf_type)
        after_num = to_int(after.get("user_comment_num")) or 0
        record["user_comment_num_after"] = after_num
        print("提交后 user_comment_num=%s" % after_num, flush=True)
    except Exception as exc:
        record["verify_error"] = "%s: %s" % (type(exc).__name__, exc)
        print("提交后校验失败: %s" % record["verify_error"], flush=True)
    return record


def _subjective_answer(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        if "content" in value or "oSubject" in value:
            answer = dict(value)
            answer.setdefault("content", "")
            answer.setdefault("time", "0")
            answer.setdefault("oSubject", {"attachments": {"filelist": []}})
            return answer
        raise ActionError("主观题答案对象格式不符合预期")
    text = str(value or "").strip()
    if not text:
        raise ActionError("主观题答案为空白")
    return {"content": text, "time": "0",
            "oSubject": {"attachments": {"filelist": []}}}


def complete_homework(cfg: dict[str, Any], data_dir: Path,
                      course: Any, classroom: dict[str, Any],
                      sessionid: str, base_url: str, leaf_id: str,
                      do_submit: bool = False,
                      yes: bool = False,
                      model: str | None = None) -> dict[str, Any]:
    leaf_id = str(leaf_id)
    cid = str(course.classroom_id)
    _ensure_kind_allowed(cfg, "homework")
    api = ClassroomClient(
        base_url=base_url,
        sessionid=sessionid,
        classroom_id=cid,
        sku_id=classroom.get("free_sku_id") or classroom.get("sku_id"),
        uv_id=classroom.get("uv_id") or classroom.get("university_id"),
        course_sign=str(classroom.get("course_sign") or ""),
    )
    api.bootstrap()
    leaf_info = api.get_leaf_info(leaf_id)
    leaf_type = to_int(leaf_info.get("leaf_type"))
    if leaf_type not in (6, 19):
        raise ActionError("这不是作业任务: leaf_type=%s" % leaf_type)
    if leaf_info.get("is_score") is not True:
        raise ActionError("该作业没有标记为计分任务")
    proportion = _score_proportion(leaf_info)
    if proportion is not None and proportion <= 0:
        raise ActionError("该作业的计分权重为 0")
    deadline = to_ms(leaf_info.get("score_deadline"))
    if deadline is not None and deadline < _now_ms() and _skip_expired(cfg):
        raise ActionError("该作业已过截止时间: %s" % format_ms(deadline))
    content = leaf_info.get("content_info") if isinstance(leaf_info.get("content_info"), dict) else {}
    if (_positive_limit(leaf_info) or _positive_limit(content)) and _skip_timed(cfg):
        raise ActionError("该作业存在时限字段，按当前配置跳过")
    course_id = str(classroom.get("course_id") or getattr(course, "course_id", "") or "")
    progress_client = YktClient(
        cfg["region"], sessionid, base_url=base_url,
        delay=float(cfg.get("request_delay_seconds", 0.8)))
    progress_data = progress_client.get_course_progress(cid, course_id)
    progress_leaf = None
    for leaf in _collect_candidates(progress_data):
        if str(leaf.get("id") or leaf.get("leaf_id")) == leaf_id:
            progress_leaf = leaf
            break
    if progress_leaf is not None:
        done, evidence = _unfinished_from_progress_value(
            progress_leaf.get("progress"), leaf_type)
        if done is False:
            print("该作业在课程进度中已完成（%s），跳过。" % evidence, flush=True)
            return {"status": "already_completed", "leaf_id": leaf_id,
                    "evidence": evidence}
    leaf_type_id = content.get("leaf_type_id")
    sku_id = classroom.get("free_sku_id") or classroom.get("sku_id") or leaf_info.get("sku_id")
    uv_id = classroom.get("uv_id") or classroom.get("university_id")
    exercise = api.get_exercise_list(leaf_type_id, sku_id, uv_id)
    problems = exercise.get("problems") or []
    if not problems:
        raise ActionError("作业没有题目")
    print("作业: %s (leaf_id=%s, 题目数=%s)" % (
        leaf_info.get("name"), leaf_id, len(problems)), flush=True)
    questions: list[dict[str, Any]] = []
    for problem in problems:
        pid = problem.get("problem_id")
        if pid is None:
            pid = (problem.get("content") or {}).get("ProblemID")
        problem_type = to_int((problem.get("content") or {}).get("ProblemType"))
        if problem_type not in (1, 2, 5, 6):
            raise ActionError("当前不支持的题型(ProblemType=%s)" % problem_type)
        question_content = problem.get("content") or {}
        options = []
        for option in question_content.get("Options") or []:
            if not isinstance(option, dict):
                continue
            options.append({
                "key": str(option.get("key") or ""),
                "text": strip_html_text(option.get("value")),
            })
        questions.append({
            "problem_id": str(pid),
            "type": problem_type,
            "question": strip_html_text(question_content.get("Body")),
            "options": options,
        })
    ds = DeepSeekClient(cfg)
    if not ds.available():
        raise ActionError("未配置 API key，无法生成答案；请在 .env 或环境变量中设置 DEEPSEEK_API_KEY")
    try:
        generated = ds.answer_homework_problems(
            questions, course=str(getattr(course, "name", "") or ""), model=model)
    except Exception as exc:
        raise ActionError("模型生成作业答案失败: %s: %s" % (
            type(exc).__name__, exc)) from exc
    prepared: list[tuple[dict[str, Any], Any]] = []
    for question, problem in zip(questions, problems):
        pid = question["problem_id"]
        raw_answer = generated.get(pid)
        question_type = question["type"]
        if question_type == 5:
            answer_payload: Any = _subjective_answer(raw_answer)
        else:
            if isinstance(raw_answer, str):
                keys = [raw_answer]
            elif isinstance(raw_answer, (list, tuple)):
                keys = [str(x) for x in raw_answer]
            else:
                raise ActionError("选择题答案应为字母或字母列表")
            keys = [k.strip().upper() for k in keys if str(k).strip()]
            if not keys:
                raise ActionError("题目 %s 的选择题答案为空" % pid)
            option_keys = {str(o.get("key", "")).upper()
                           for o in question.get("options") or [] if o.get("key")}
            if option_keys and any(key not in option_keys for key in keys):
                raise ActionError("题目 %s 的答案不在选项范围内" % pid)
            answer_payload = keys
        prepared.append((problem, answer_payload))
    for problem, answer_obj in prepared:
        answer_view = (len(answer_obj.get("content") or "")
                       if isinstance(answer_obj, dict)
                       else ",".join(str(x) for x in answer_obj))
        problem_id = str((problem.get("problem_id") or
                          (problem.get("content") or {}).get("ProblemID")))
        print("  题目 %s 类型=%s，答案=%s" % (
            problem_id,
            (problem.get("content") or {}).get("ProblemType"),
            answer_view), flush=True)
    if not do_submit:
        print("未提交（dry-run）；本工具不保存答题记录。", flush=True)
        return {"status": "dry-run", "leaf_id": leaf_id, "problem_count": len(prepared)}
    if not yes:
        reply = input("确认提交以上作业答案？[y/N] ").strip().lower()
        if reply not in ("y", "yes", "是"):
            print("已取消提交。", flush=True)
            return {"status": "cancelled", "leaf_id": leaf_id}
    responses = []
    for problem, answer_obj in prepared:
        response = api.problem_apply(
            problem.get("problem_id") or (problem.get("content") or {}).get("ProblemID"),
            answer_obj, uv_id)
        responses.append(response)
        print("  已提交问题 %s" % (
            problem.get("problem_id") or (problem.get("content") or {}).get("ProblemID")),
            flush=True)
        time.sleep(1.0)
    after = progress_client.get_course_progress(cid, course_id)
    after_leaf = None
    for leaf in _collect_candidates(after):
        if str(leaf.get("id") or leaf.get("leaf_id")) == leaf_id:
            after_leaf = leaf
            break
    result = {
        "status": "submitted",
        "leaf_id": leaf_id,
        "leaf_name": leaf_info.get("name"),
        "progress_after": after_leaf.get("progress") if after_leaf else None,
    }
    print("提交后进度: %s" % (result.get("progress_after"),), flush=True)
    return result
