"""Remember the camera IP, username, window, and copy choice.

Never the password.
"""

import json
import os
from pathlib import Path

MIN_WINDOW_W = 880
MIN_WINDOW_H = 640
MAX_WINDOW = 8192
SEGMENT_MINUTES = (5, 15, 30, 60)
DEFAULT_SEGMENT = 30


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


def copy_enabled(data: dict) -> bool:
    value = data.get("copy_to_pc", True)
    if not isinstance(value, bool):
        return True
    return value


def segment_choice(data: dict) -> int:
    value = data.get("segment_minutes")
    if isinstance(value, bool) or value not in SEGMENT_MINUTES:
        return DEFAULT_SEGMENT
    return int(value)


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
    if isinstance(data.get("copy_to_pc"), bool):
        loaded["copy_to_pc"] = data["copy_to_pc"]
    choice = data.get("segment_minutes")
    if choice in SEGMENT_MINUTES and not isinstance(choice, bool):
        loaded["segment_minutes"] = choice
    return loaded


def save_config(
    path,
    host,
    username,
    width=None,
    height=None,
    segment=None,
    copy=None,
) -> None:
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
    if segment is None:
        if previous.get("segment_minutes") in SEGMENT_MINUTES:
            payload["segment_minutes"] = previous["segment_minutes"]
    elif segment in SEGMENT_MINUTES and not isinstance(segment, bool):
        payload["segment_minutes"] = segment
    if copy is None:
        if isinstance(previous.get("copy_to_pc"), bool):
            payload["copy_to_pc"] = previous["copy_to_pc"]
    elif isinstance(copy, bool):
        payload["copy_to_pc"] = copy
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )
