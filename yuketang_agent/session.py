from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .config import load_dotenv, resolve_data_dir


def session_file(data_dir: Path, region: str) -> Path:
    return data_dir / ("session_%s.json" % region)


def load_session(data_dir: Path, region: str) -> dict[str, Any] | None:
    path = session_file(data_dir, region)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("region") != region:
        return None
    if not isinstance(data.get("sessionid"), str) or not data["sessionid"]:
        return None
    return data


def save_session(data_dir: Path, region: str, sessionid: str, user: dict[str, Any],
                 display_name: str = "", base_url: str = "") -> dict[str, Any]:
    data_dir.mkdir(parents=True, exist_ok=True)
    minimal = {
        k: user.get(k)
        for k in ("id", "name", "school", "school_number")
        if user.get(k) is not None
    }
    data = {
        "region": region,
        "base_url": base_url,
        "sessionid": sessionid,
        "user": minimal,
        "display_name": display_name,
        "updated_at": int(time.time()),
    }
    path = session_file(data_dir, region)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass
    return data


def clear_session(data_dir: Path, region: str) -> bool:
    """Remove the locally stored session for a region."""
    path = session_file(data_dir, region)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
