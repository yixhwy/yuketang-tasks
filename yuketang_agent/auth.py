from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

import requests

from .client import UA, YktClient, YktError, read_status
from .config import REGIONS


def request_qr(base_url: str) -> dict[str, str]:
    url = base_url.rstrip("/") + "/api/v3/user/login/app-web-pre-info"
    try:
        resp = requests.get(url, timeout=20, headers={
            "Accept": "application/json,text/plain,*/*",
            "User-Agent": UA,
            "Referer": base_url.rstrip("/") + "/web",
        })
    except requests.RequestException as exc:
        raise YktError("获取二维码失败: %s" % type(exc).__name__,
                       retryable=True, next_action="retry") from exc
    if resp.status_code >= 400:
        raise YktError("获取二维码失败: HTTP %s" % resp.status_code,
                       status=resp.status_code,
                       retryable=resp.status_code >= 500)
    try:
        body = resp.json()
    except ValueError as exc:
        raise YktError("二维码响应不是 JSON", status=resp.status_code) from exc
    status = read_status(body)
    if not status["ok"]:
        raise YktError(status["message"] or "获取二维码被拒绝",
                       code=status["code"], family=status["family"])
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        raise YktError("二维码响应缺少 data")
    content = data.get("qrContent")
    token = data.get("token")
    if not content or not token:
        raise YktError("二维码响应缺少 qrContent/token",
                       next_action="report schema change")
    return {"qrContent": str(content), "token": str(token)}


def _qr_image(qr_content: str):
    import qrcode
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(qr_content)
    qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white")


def _render_terminal_qr(image_path: Path) -> None:
    try:
        from PIL import Image, ImageOps
        img = Image.open(image_path).convert("L")
        img = ImageOps.expand(img, border=max(4, img.width // 20), fill=255)
        img = img.resize((60, 120))
        px = img.load()
        lines = []
        for y in range(0, 120, 2):
            row = []
            for x in range(60):
                top = px[x, y] < 140
                bottom = px[x, y + 1] < 140
                if top and bottom:
                    row.append("█")
                elif top:
                    row.append("▀")
                elif bottom:
                    row.append("▄")
                else:
                    row.append(" ")
            lines.append("".join(row))
        print("\n".join(lines), flush=True)
    except Exception:
        pass


def show_qr(qr_content: str, data_dir: Path, open_image: bool = True) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / ("login_qr_%s.png" % time.strftime("%Y%m%d_%H%M%S"))
    try:
        image = _qr_image(qr_content)
        image.save(str(path))
    except Exception as exc:
        raise YktError("生成二维码图片失败: %s" % exc) from exc
    print("请用微信扫描下面的二维码登录雨课堂（约 5 分钟内有效）。", flush=True)
    print("二维码图片: %s" % path, flush=True)
    _render_terminal_qr(path)
    if open_image:
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(path))
            else:
                import webbrowser
                webbrowser.open(path.as_uri())
        except Exception:
            pass
    return path


def _extract_sessionid(http: requests.Session,
                       response: requests.Response | None = None) -> str:
    jars = []
    if response is not None:
        try:
            jars.append(response.cookies)
        except Exception:
            pass
    try:
        jars.append(http.cookies)
    except Exception:
        pass
    for jar in jars:
        try:
            value = jar.get("sessionid")
            if value:
                return str(value)
        except Exception:
            pass
    if response is not None:
        header = response.headers.get("Set-Cookie") or response.headers.get("set-cookie") or ""
        match = re.search(r"(?:^|[;,]\s*)sessionid=([^;]+)", header)
        if match:
            return match.group(1)
        try:
            body = response.json()
        except Exception:
            body = None
        if isinstance(body, dict):
            data = body.get("data")
            if isinstance(data, dict) and data.get("sessionid"):
                return str(data["sessionid"])
    return ""


def _post_web_login(http: requests.Session, base_url: str,
                    user_id: Any, auth: Any) -> requests.Response:
    base_url = base_url.rstrip("/")
    return http.post(
        base_url + "/pc/web_login",
        json={"UserID": user_id, "Auth": auth},
        timeout=20,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json,text/plain,*/*",
            "User-Agent": UA,
            "Origin": base_url,
            "Referer": base_url + "/web",
        },
    )


def login_flow(base_url: str, region: str, data_dir: Path,
               open_image: bool = True,
               on_qr: Callable[[Path], None] | None = None,
               deadline_seconds: float = 300,
               poll_timeout: float = 35) -> dict[str, Any]:
    """QR login. Returns {sessionid, user, display_name}."""
    if region not in REGIONS:
        raise YktError("未知区域: %s" % region)
    http = requests.Session()
    base_url = base_url.rstrip("/")
    auth_headers = {
        "Accept": "application/json,text/plain,*/*",
        "Content-Type": "application/json",
        "User-Agent": UA,
        "Referer": base_url + "/web",
    }
    started = time.time()
    deadline = started + deadline_seconds
    while time.time() < deadline:
        ticket = request_qr(base_url)
        qr_path = show_qr(ticket["qrContent"], data_dir, open_image)
        if on_qr is not None:
            on_qr(qr_path)
        token = ticket["token"]
        qr_issued = time.time()
        while time.time() < deadline and time.time() - qr_issued < 330:
            try:
                resp = http.post(
                    base_url + "/api/v3/user/login/app-web-login",
                    json={"token": token},
                    headers=auth_headers,
                    timeout=poll_timeout,
                )
            except requests.Timeout:
                continue
            except requests.RequestException as exc:
                print("登录连接异常: %s，继续等待..." % type(exc).__name__, flush=True)
                time.sleep(1.5)
                continue
            if resp.status_code == 400:
                print("二维码已失效，重新获取...", flush=True)
                break
            if resp.status_code in (504, 408) or resp.status_code >= 500:
                continue
            if resp.status_code != 200:
                time.sleep(1.0)
                continue
            try:
                body = resp.json()
            except ValueError:
                time.sleep(1.0)
                continue
            if isinstance(body, dict) and body.get("code") == 50400:
                print("二维码已失效，重新获取...", flush=True)
                break
            status = read_status(body)
            if not status["ok"]:
                if status["code"] in ("50400", 50400):
                    print("二维码已失效，重新获取...", flush=True)
                    break
                time.sleep(0.8)
                continue
            data = body.get("data") if isinstance(body, dict) else None
            if not isinstance(data, dict) or not data.get("UserID") or not data.get("Auth"):
                time.sleep(0.8)
                continue
            user_id = data.get("UserID")
            auth_value = data.get("Auth")
            display_name = str(data.get("Name") or "")
            sessionid = _extract_sessionid(http, resp)
            if not sessionid:
                try:
                    login_resp = _post_web_login(http, base_url, user_id, auth_value)
                except requests.RequestException as exc:
                    raise YktError("网页登录请求失败: %s" % type(exc).__name__) from exc
                if login_resp.status_code >= 400:
                    raise YktError("网页登录失败: HTTP %s" % login_resp.status_code,
                                   status=login_resp.status_code)
                sessionid = _extract_sessionid(http, login_resp)
            if not sessionid:
                raise YktError("登录成功但没有取得 sessionid",
                               next_action="retry login")
            client = YktClient(region, sessionid, base_url=base_url)
            try:
                user = client.verify()
            except YktError as exc:
                raise YktError("登录后会话校验失败: %s" % exc,
                               code=exc.code, next_action="retry login") from exc
            return {"sessionid": sessionid, "user": user,
                    "display_name": display_name, "base_url": base_url}
        else:
            # Inner loop timed out (QR window); request a fresh code.
            continue
    raise YktError("登录超时，请重新运行 login")
