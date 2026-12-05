"""Remember the camera IP and username. Never the password."""

import json
import os
from pathlib import Path


def config_path():
    appdata = os.environ.get("APPDATA")
    root = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return root / "mipc-local" / "config.json"


def load_config(path):
    file = Path(path)
    if not file.exists():
        return {"host": "", "username": ""}
    data = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Config must be an object")
    if "password" in data:
        raise ValueError("Config must not contain a password")
    return {
        "host": str(data.get("host") or ""),
        "username": str(data.get("username") or ""),
    }


def save_config(path, host, username):
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    payload = {"host": host, "username": username}
    file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
