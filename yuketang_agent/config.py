from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

REGIONS = {
    "standard": "www.yuketang.cn",
    "hetang": "pro.yuketang.cn",
    "changjiang": "changjiang.yuketang.cn",
    "huanghe": "huanghe.yuketang.cn",
}

REGION_NAMES = {
    "standard": "雨课堂标准版",
    "hetang": "荷塘雨课堂",
    "changjiang": "长江雨课堂",
    "huanghe": "黄河雨课堂",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "region": "standard",
    "base_url": "https://www.yuketang.cn",
    "course_query": "",
    "course_id": "",
    "task_filter": {
        "unfinished": True,
        "scored_only": True,
        "types": ["exam", "discussion", "homework"],
    },
    "completion": {
        "allowed_kinds": ["discussion", "homework"],
        "skip_expired": True,
        "skip_timed": True,
    },
    "login": {"method": "qr", "open_qr_image": True},
    "deepseek": {
        "base_url": "https://api.deepseek.com",
        "models": ["deepseek-chat"],
        "api_key_env": "DEEPSEEK_API_KEY",
        "timeout_seconds": 60,
    },
    "mode": "scan",
    "submission": {"require_confirm": True, "auto_submit": False},
    "request_delay_seconds": 0.8,
    "browser": {
        "channel": "msedge",
        "headless": False,
        "profile_dir": "data/browser-profile",
    },
    "data_dir": "data",
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_dotenv(path: Path | None = None) -> None:
    """Load simple KEY=VALUE lines from .env without overriding the environment."""
    path = path or ROOT / ".env"
    if not path.exists():
        return
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, value)
    except Exception:
        pass


def load_config(path: str | os.PathLike[str] | None = None) -> tuple[dict[str, Any], Path]:
    config_path = Path(path).expanduser() if path else ROOT / "config.json"
    raw: dict[str, Any] = {}
    if config_path.exists():
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    elif (ROOT / "config.example.json").exists():
        raw = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
    cfg = deep_merge(DEFAULT_CONFIG, raw if isinstance(raw, dict) else {})
    region = str(cfg.get("region") or "standard")
    if region not in REGIONS:
        raise ValueError("未知 region: %s（可选: %s）" % (region, ", ".join(REGIONS)))
    cfg["region"] = region
    if not cfg.get("base_url"):
        cfg["base_url"] = "https://" + REGIONS[region]
    cfg["base_url"] = str(cfg["base_url"]).rstrip("/")
    return cfg, config_path.resolve()


def resolve_data_dir(cfg: dict[str, Any], config_path: Path, override: str | None = None) -> Path:
    if override:
        data_dir = Path(override).expanduser()
    else:
        data_dir = Path(str(cfg.get("data_dir") or "data")).expanduser()
    if not data_dir.is_absolute():
        data_dir = (config_path.parent / data_dir).resolve()
    return data_dir


def get_deepseek_key(cfg: dict[str, Any]) -> str:
    ds = cfg.get("deepseek") or {}
    env_name = str(ds.get("api_key_env") or "DEEPSEEK_API_KEY")
    return str(os.environ.get(env_name) or "").strip()


def get_browser_profile_dir(cfg: dict[str, Any], config_path: Path, data_dir: Path) -> Path:
    browser = cfg.get("browser") or {}
    raw = str(browser.get("profile_dir") or "data/browser-profile")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (config_path.parent / path).resolve()
    return path
