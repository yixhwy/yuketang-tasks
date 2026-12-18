from __future__ import annotations

import json
import logging
import re
from typing import Any

import requests

from .config import get_deepseek_key

log = logging.getLogger("yuketang_agent")


class DeepSeekError(RuntimeError):
    pass


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
    except ValueError:
        match = re.search(r"\{.*\}", cleaned, flags=re.S)
        if not match:
            raise DeepSeekError("模型响应不是 JSON 对象")
        try:
            parsed = json.loads(match.group(0))
        except ValueError as exc:
            raise DeepSeekError("模型响应不是合法 JSON") from exc
    if not isinstance(parsed, dict):
        raise DeepSeekError("模型响应最外层必须是 JSON 对象")
    return parsed


class DeepSeekClient:
    def __init__(self, cfg: dict[str, Any], logger: logging.Logger | None = None):
        ds = cfg.get("deepseek") or {}
        self.base_url = str(ds.get("base_url") or "https://api.deepseek.com").rstrip("/")
        self.models = [str(m) for m in (ds.get("models") or ["deepseek-chat"])
                       if str(m).strip()]
        self.api_key = get_deepseek_key(cfg)
        self.timeout = float(ds.get("timeout_seconds") or 60)
        self.log = logger or log

    def available(self) -> bool:
        return bool(self.api_key)

    def chat(self, messages: list[dict[str, Any]], model: str | None = None,
             temperature: float = 0.6, max_tokens: int = 900) -> str:
        if not self.api_key:
            raise DeepSeekError("未配置 API key，请在 .env 或环境变量中设置 DEEPSEEK_API_KEY")
        model = model or self.models[0]
        url = self.base_url + "/chat/completions"
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        try:
            response = requests.post(
                url,
                headers={
                    "Authorization": "Bearer " + self.api_key,
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise DeepSeekError("模型请求失败: %s" % type(exc).__name__) from exc
        if response.status_code >= 400:
            detail = ""
            try:
                detail = response.text[:300]
            except Exception:
                pass
            raise DeepSeekError("模型 HTTP %s: %s" % (response.status_code, detail))
        try:
            data = response.json()
        except ValueError as exc:
            raise DeepSeekError("模型响应不是 JSON") from exc
        choices = data.get("choices") or []
        if not choices:
            raise DeepSeekError("模型响应没有 choices")
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") if isinstance(part, dict) else str(part)
                for part in content)
        if not isinstance(content, str) or not content.strip():
            raise DeepSeekError("模型响应内容为空")
        return content.strip()

    def test_connection(self, model: str | None = None) -> str:
        return self.chat([
            {"role": "user", "content": "Reply with the word OK only."},
        ], model=model, temperature=0, max_tokens=16)

    def answer_discussion(self, prompt_text: str, title: str = "",
                          course: str = "", model: str | None = None) -> str:
        system = (
            "You are an assistant helping a university student complete an "
            "assignment. Write an original response to the task. Follow the "
            "language, length, format and citation requirements stated in the "
            "task. If no length is specified, keep the response concise and "
            "clear. Do not invent sources, quotations or facts. Output only "
            "the answer text, without markdown fences or a preface."
        )
        context = "Course: %s\nTask title: %s\n\nPrompt:\n%s" % (
            course or "(not specified)", title or "(untitled)",
            prompt_text.strip())
        return self.chat([
            {"role": "system", "content": system},
            {"role": "user", "content": context},
        ], model=model, temperature=0.6, max_tokens=1500)

    def answer_homework_problems(
        self,
        questions: list[dict[str, Any]],
        course: str = "",
        model: str | None = None,
    ) -> dict[str, Any]:
        """Return a mapping of problem id to generated answer.

        Objective questions should map to a list of option letters; subjective
        questions should map to a string.
        """
        system = (
            "You are answering exercise questions for a university course. "
            "Use the provided question text and options only. Return a single "
            "JSON object whose keys are the problem_id values. For single-choice, "
            "multi-choice and judgment questions, the value must be an array "
            "of option letters. For short-answer/subjective questions, the value "
            "must be a string. Do not add markdown fences or extra prose."
        )
        user = "Course: %s\n\nQuestions:\n%s" % (
            course or "(not specified)",
            json.dumps(questions, ensure_ascii=False, indent=2),
        )
        response = self.chat([
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ], model=model, temperature=0.2, max_tokens=2500)
        parsed = _parse_json_object(response)
        answers: dict[str, Any] = {}
        for question in questions:
            pid = str(question.get("problem_id"))
            if pid not in parsed:
                raise DeepSeekError("模型响应缺少题目 %s 的答案" % pid)
            value = parsed[pid]
            if question.get("type") in (1, 2, 6):
                if isinstance(value, str):
                    value = [value]
                if not isinstance(value, list):
                    raise DeepSeekError("题目 %s 的模型答案应为选项字母数组" % pid)
                answers[pid] = [str(item).strip() for item in value if str(item).strip()]
            else:
                if isinstance(value, list) and len(value) == 1:
                    value = value[0]
                if not isinstance(value, str):
                    raise DeepSeekError("题目 %s 的模型答案应为文本" % pid)
                answers[pid] = value.strip()
        return answers
