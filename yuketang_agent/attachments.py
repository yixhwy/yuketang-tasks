from __future__ import annotations

import io
import logging
from typing import Any

import requests

from .client import UA

log = logging.getLogger("yuketang_agent")


def _attachment_value(item: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = item.get(key)
        if value:
            return str(value)
    return ""


def _is_pdf(item: dict[str, Any], name: str, url: str) -> bool:
    file_type = _attachment_value(item, ("file_type", "type", "extension"))
    if "pdf" in file_type.lower() or name.lower().endswith(".pdf"):
        return True
    return url.lower().split("?", 1)[0].endswith(".pdf")


def extract_attachment_text(attachments: Any, timeout: float = 30.0,
                            max_chars: int = 20000) -> str:
    """Download PDF attachments in memory and return concatenated text.

    The function deliberately does not write files to disk. It returns an
    empty string when no readable PDF text is available.
    """
    if not isinstance(attachments, list):
        return ""
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("缺少 pypdf，请先安装 requirements.txt 中的依赖") from exc

    chunks: list[str] = []
    for item in attachments:
        if not isinstance(item, dict):
            continue
        url = _attachment_value(item, ("file_url", "download_url", "url", "fileUrl"))
        name = _attachment_value(item, ("file_name", "file_title", "name", "title"))
        if not url or not _is_pdf(item, name, url):
            continue
        try:
            response = requests.get(url, timeout=timeout, headers={"User-Agent": UA})
            response.raise_for_status()
            reader = PdfReader(io.BytesIO(response.content))
            text = "\n".join((page.extract_text() or "") for page in reader.pages).strip()
        except Exception as exc:
            log.warning("读取附件 %s 失败: %s", name or url, type(exc).__name__)
            continue
        if not text:
            log.warning("附件 %s 没有可提取的文本", name or url)
            continue
        chunks.append("[附件: %s]\n%s" % (name or "PDF", text))
        if sum(len(chunk) for chunk in chunks) >= max_chars:
            break

    combined = "\n\n".join(chunks)
    if len(combined) > max_chars:
        combined = combined[:max_chars] + "\n...[附件文本已截断]"
    return combined
