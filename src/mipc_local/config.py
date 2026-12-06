"""Remember the camera IP, username, and window size. Never the password."""

import json
import os
from pathlib import Path

MIN_WINDOW_W = 880
MIN_WINDOW_H = 640
MAX_WINDOW = 8192


def config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    root = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return root / "mipc-local" / "config.json"


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Config must be an object")
    if "password" in data:
        raise ValueError("Config must not contain a password")
    return data


def window_size(data: dict) -> tuple[int, int] | None:
    width = data.get("window_width")
    height = data.get("window_height")
    if isinstance(width, bool) or isinstance(height, bool):
        return None
    if not isinstance(width, int) or not isinstance(height, int):
        return None
    if width < MIN_WINDOW_W or height < MIN_WINDOW_H:
        return None
    if width > MAX_WINDOW or height > MAX_WINDOW:
        return None
    return width, height


def load_config(path) -> dict:
    data = _read(Path(path))
    loaded = {
        "host": str(data.get("host") or ""),
        "username": str(data.get("username") or ""),
    }
    size = window_size(data)
    if size is not None:
        loaded["window_width"] = size[0]
        loaded["window_height"] = size[1]
    return loaded


def save_config(path, host, username, width=None, height=None) -> None:
    file = Path(path)
    previous = _read(file)
    payload: dict[str, object] = {"host": host, "username": username}
    if width is None and height is None:
        size = window_size(previous)
    else:
        size = window_size(
            {"window_width": width, "window_height": height}
        )
    if size is not None:
        payload["window_width"] = size[0]
        payload["window_height"] = size[1]
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )
