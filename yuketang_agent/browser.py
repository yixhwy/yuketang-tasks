from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import get_browser_profile_dir
from .tasks import write_snapshot


def probe_course_page(args: Any, cfg: dict[str, Any], data_dir: Path,
                      course: Any, session: dict[str, Any],
                      client: Any) -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("缺少 playwright，请先用目标 Python 安装 requirements.txt")
        return 1
    base_url = str(session.get("base_url") or cfg.get("base_url") or "").rstrip("/")
    url = args.url or (base_url + "/v2/web/studentLog/" + str(course.classroom_id))
    browser_cfg = cfg.get("browser") or {}
    profile_dir = get_browser_profile_dir(cfg, Path(cfg.get("_config_path") or "."),
                                          data_dir)
    profile_dir.mkdir(parents=True, exist_ok=True)
    hostile = urlparse(url)
    if hostile.hostname and hostile.hostname != urlparse(base_url).hostname:
        print("拒绝打开非当前雨课堂域名的页面: %s" % hostile.hostname)
        return 2
    headless = bool(browser_cfg.get("headless", False)) or bool(getattr(args, "no_open", False))
    channel = str(browser_cfg.get("channel") or "msedge")
    captured: list[dict[str, Any]] = []
    print("启动浏览器（%s），打开: %s" % (channel, url), flush=True)
    try:
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                channel=channel,
                headless=headless,
                viewport={"width": 1440, "height": 1000},
                locale="zh-CN",
            )
            try:
                context.add_cookies([{
                    "name": "sessionid",
                    "value": str(session["sessionid"]),
                    "url": base_url + "/",
                }])
                page = context.pages[0] if context.pages else context.new_page()

                def on_response(response):
                    try:
                        url_text = response.url
                        if (response.request.resource_type in ("xhr", "fetch")
                                or "/api/" in url_text or "/v2/api/" in url_text):
                            ctype = response.headers.get("content-type", "")
                            body = None
                            if "json" in ctype.lower():
                                try:
                                    body = response.json()
                                except Exception:
                                    body = None
                            captured.append({
                                "method": response.request.method,
                                "url": url_text,
                                "status": response.status,
                                "content_type": ctype,
                                "json": body,
                            })
                    except Exception:
                        pass

                page.on("response", on_response)
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                print("页面已打开；等待 %.0f 秒供页面加载/手动切换“未完成/仅计分”。" %
                      float(getattr(args, "wait", 20.0)), flush=True)
                try:
                    page.wait_for_timeout(int(float(getattr(args, "wait", 20.0)) * 1000))
                except Exception:
                    pass
                stamp = time.strftime("%Y%m%d_%H%M%S")
                out_dir = data_dir / "snapshots"
                out_dir.mkdir(parents=True, exist_ok=True)
                shot = out_dir / ("browser_%s.png" % stamp)
                try:
                    page.screenshot(path=str(shot), full_page=True)
                except Exception:
                    shot = None
                html_path = out_dir / ("browser_%s.html" % stamp)
                try:
                    html_path.write_text(page.content(), encoding="utf-8")
                except Exception:
                    html_path = None
                cap_path = write_snapshot(data_dir, "browser_capture", {
                    "url": url,
                    "course": course.to_dict(),
                    "captured_at": int(time.time()),
                    "responses": captured[:300],
                })
                print("响应数: %d" % len(captured), flush=True)
                print("浏览器捕获: %s" % cap_path, flush=True)
                if shot:
                    print("截图: %s" % shot, flush=True)
                if html_path:
                    print("页面 HTML: %s" % html_path, flush=True)
            finally:
                try:
                    context.close()
                except Exception:
                    pass
    except Exception as exc:
        print("浏览器探测失败: %s: %s" % (type(exc).__name__, exc))
        return 1
    return 0
