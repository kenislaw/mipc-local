"""Remember the camera IP, username, window, and copy choice.

Never the password. Slider values, the copy folder, and the picture
size are kept only when they are valid.
"""

import json
import os
from pathlib import Path

MIN_WINDOW_W = 880
MIN_WINDOW_H = 640
MAX_WINDOW = 8192
SEGMENT_MINUTES = (5, 15, 30, 45, 60)
DEFAULT_SEGMENT = 30
PICTURE_SIZES = ("main", "small")
SLIDER_KEYS = (
    "brightness",
    "contrast",
    "color",
    "sharpness",
    "microphone",
    "speaker",
    "day_sensitivity",
    "night_sensitivity",
)
DEFAULT_SLIDERS = {
    "brightness": 50,
    "contrast": 60,
    "color": 55,
    "sharpness": 40,
    "microphone": 60,
    "speaker": 0,
    "day_sensitivity": 90,
    "night_sensitivity": 90,
}


def config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    root = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return root / "mipc-local" / "config.json"


def broken_path(path: Path) -> Path:
    """Where an unreadable config.json is kept when it is replaced.

    An earlier kept file is never overwritten: the next free of
    config.json.broken, config.json.broken.1, config.json.broken.2, ...
    """
    kept = path.with_name(path.name + ".broken")
    number = 0
    while kept.exists():
        number += 1
        kept = path.with_name(f"{path.name}.broken.{number}")
    return kept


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


def browser_lan(data: dict) -> bool:
    """Other devices may open the browser page. Off unless chosen."""
    return data.get("browser_lan") is True


def picture_only(data: dict) -> bool:
    # Only an explicit true hides the controls.
    return data.get("picture_only") is True


def brighten(data: dict) -> bool:
    """Dark, flat pictures are stretched on screen: on unless turned off."""
    return data.get("brighten") is not False


def motion_alert(data: dict) -> bool:
    return data.get("motion_alert") is True


def segment_choice(data: dict) -> int:
    value = data.get("segment_minutes")
    if isinstance(value, bool) or value not in SEGMENT_MINUTES:
        return DEFAULT_SEGMENT
    return int(value)


def default_sliders() -> dict[str, int]:
    return dict(DEFAULT_SLIDERS)


def slider_values(data: dict) -> dict[str, int] | None:
    raw = data.get("sliders")
    if not isinstance(raw, dict):
        return None
    found: dict[str, int] = {}
    for key in SLIDER_KEYS:
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        if value < 0 or value > 100:
            return None
        found[key] = value
    return found


def footage_choice(data: dict) -> str | None:
    value = data.get("footage_dir")
    if not isinstance(value, str) or not value or "://" in value:
        return None
    if not Path(value).is_absolute():
        return None
    return str(Path(value))


def picture_choice(data: dict) -> str | None:
    value = data.get("picture_size")
    if value not in PICTURE_SIZES:
        return None
    return str(value)


def motion_zones(data: dict) -> frozenset[tuple[int, int]]:
    """Ignored motion zones, stored as rows of "." and "#"."""
    from mipc_local.play import ZONE_COLUMNS, ZONE_ROWS

    rows = data.get("motion_ignore")
    if not isinstance(rows, list) or len(rows) != ZONE_ROWS:
        return frozenset()
    found: set[tuple[int, int]] = set()
    for row, line in enumerate(rows):
        if (
            not isinstance(line, str)
            or len(line) != ZONE_COLUMNS
            or set(line) - {".", "#"}
        ):
            return frozenset()
        found.update(
            (column, row) for column, mark in enumerate(line) if mark == "#"
        )
    return frozenset(found)


def zone_rows(zones: frozenset[tuple[int, int]]) -> list[str]:
    from mipc_local.play import ZONE_COLUMNS, ZONE_ROWS

    return [
        "".join(
            "#" if (column, row) in zones else "."
            for column in range(ZONE_COLUMNS)
        )
        for row in range(ZONE_ROWS)
    ]


def stored_spots(data: dict) -> dict[int, tuple[int, int]]:
    """Positions kept on this PC: slot to steps from the corner (#133)."""
    from mipc_local.aim import LIMIT
    from mipc_local.hardware import POSITION_SLOTS

    raw = data.get("positions")
    if not isinstance(raw, dict):
        return {}
    found: dict[int, tuple[int, int]] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.isdigit():
            continue
        slot = int(key)
        if slot < 1 or slot > POSITION_SLOTS:
            continue
        if not isinstance(value, list) or len(value) != 2:
            continue
        if not all(
            isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= LIMIT
            for n in value
        ):
            continue
        found[slot] = (value[0], value[1])
    return found


def move_step(data: dict) -> int:
    from mipc_local.aim import DEFAULT_MOVE_STEP, MOVE_STEPS

    value = data.get("move_step")
    if isinstance(value, bool) or value not in MOVE_STEPS:
        return DEFAULT_MOVE_STEP
    return int(value)


def pan_range(data: dict) -> tuple[int, int] | None:
    """The far stops calibration found, in steps from the corner."""
    from mipc_local.aim import LIMIT

    value = data.get("pan_range")
    if not isinstance(value, list) or len(value) != 2:
        return None
    if not all(
        isinstance(n, int) and not isinstance(n, bool) and 0 < n <= LIMIT
        for n in value
    ):
        return None
    return (value[0], value[1])


def view_scale(data: dict) -> tuple[float, float] | None:
    """Thumbnail pixels the picture shifts per step, signed (#140)."""
    value = data.get("view_scale")
    if not isinstance(value, list) or len(value) != 2:
        return None
    if not all(
        isinstance(n, (int, float))
        and not isinstance(n, bool)
        and 0.02 <= abs(n) <= 5
        for n in value
    ):
        return None
    return (float(value[0]), float(value[1]))


def motor_speed(data: dict) -> tuple[float, float] | None:
    """Steps per second the motors turn, measured by Calibrate (#142)."""
    value = data.get("motor_speed")
    if not isinstance(value, list) or len(value) != 2:
        return None
    if not all(
        isinstance(n, (int, float)) and not isinstance(n, bool) and 1 <= n <= 1000
        for n in value
    ):
        return None
    return (float(value[0]), float(value[1]))


def night_by_pc(data: dict) -> bool:
    return data.get("night_pc") is True


# How far a Go misses its stored view on each axis, by the side it arrives
# from, learned from the fine-tune (#203): "x+" is a pan arriving moving
# right. At most BIAS_MAX steps.
BIAS_KEYS = ("x+", "x-", "y+", "y-")
BIAS_MAX = 3.0


def arrival_bias(data: dict) -> dict[str, float]:
    value = data.get("arrival_bias")
    found = {key: 0.0 for key in BIAS_KEYS}
    if isinstance(value, dict):
        for key in BIAS_KEYS:
            n = value.get(key)
            if isinstance(n, (int, float)) and not isinstance(n, bool) and abs(n) <= BIAS_MAX:
                found[key] = float(n)
    return found


def night_levels(data: dict) -> tuple[int, int] | None:
    """The night vision on and off levels from Set dark level, if set."""
    value = data.get("night_levels")
    if (
        isinstance(value, list)
        and len(value) == 2
        and all(isinstance(v, int) and not isinstance(v, bool) for v in value)
        and 0 < value[0] < value[1] <= 255
    ):
        return value[0], value[1]
    return None


def frame_rate_first(data: dict) -> bool | None:
    """True or False once the owner chose; None before (#145)."""
    value = data.get("frame_rate_first")
    return value if isinstance(value, bool) else None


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
    if browser_lan(data):
        loaded["browser_lan"] = True
    if picture_only(data):
        loaded["picture_only"] = True
    if motion_alert(data):
        loaded["motion_alert"] = True
    if not brighten(data):
        loaded["brighten"] = False
    zones = motion_zones(data)
    if zones:
        loaded["motion_ignore"] = zone_rows(zones)
    spots = stored_spots(data)
    if spots:
        loaded["positions"] = {str(k): list(v) for k, v in spots.items()}
    if "move_step" in data:
        loaded["move_step"] = move_step(data)
    far = pan_range(data)
    if far is not None:
        loaded["pan_range"] = list(far)
    scale = view_scale(data)
    if scale is not None:
        loaded["view_scale"] = list(scale)
    speed = motor_speed(data)
    if speed is not None:
        loaded["motor_speed"] = list(speed)
    if night_by_pc(data):
        loaded["night_pc"] = True
    if frame_rate_first(data) is not None:
        loaded["frame_rate_first"] = frame_rate_first(data)
    if night_levels(data) is not None:
        loaded["night_levels"] = list(night_levels(data))
    if any(arrival_bias(data).values()):
        loaded["arrival_bias"] = arrival_bias(data)
    choice = data.get("segment_minutes")
    if choice in SEGMENT_MINUTES and not isinstance(choice, bool):
        loaded["segment_minutes"] = choice
    sliders = slider_values(data)
    if sliders is not None:
        loaded["sliders"] = sliders
    folder = footage_choice(data)
    if folder is not None:
        loaded["footage_dir"] = folder
    size_name = picture_choice(data)
    if size_name is not None:
        loaded["picture_size"] = size_name
    return loaded


def save_config(
    path,
    host,
    username,
    width=None,
    height=None,
    segment=None,
    copy=None,
    sliders: dict[str, int] | None = None,
    footage_dir: str | None = None,
    picture_size: str | None = None,
    lan: bool | None = None,
    only_picture: bool | None = None,
    alert: bool | None = None,
    zones: frozenset[tuple[int, int]] | None = None,
    spots: dict[int, tuple[int, int]] | None = None,
    step: int | None = None,
    far: tuple[int, int] | None = None,
    scale: tuple[float, float] | None = None,
    speed: tuple[float, float] | None = None,
    night_pc: bool | None = None,
    frame_rate: bool | None = None,
    levels: tuple[int, int] | None = None,
    bias: dict[str, float] | None = None,
    bright: bool | None = None,
) -> None:
    file = Path(path)
    try:
        previous = _read(file)
    except ValueError:
        # A broken or unsafe file would block every save. Keep it beside
        # the new one so the owner can copy settings back by hand.
        os.replace(file, broken_path(file))
        previous = {}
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
    if lan is None:
        lan = browser_lan(previous)
    if lan is True:
        payload["browser_lan"] = True
    if only_picture is None:
        only_picture = picture_only(previous)
    if only_picture is True:
        payload["picture_only"] = True
    if bright is None:
        bright = brighten(previous)
    if bright is False:
        payload["brighten"] = False
    if alert is None:
        alert = motion_alert(previous)
    if alert is True:
        payload["motion_alert"] = True
    if zones is None:
        zones = motion_zones(previous)
    else:
        # Through the row form, so only zones inside the grid are kept.
        zones = motion_zones({"motion_ignore": zone_rows(zones)})
    if zones:
        payload["motion_ignore"] = zone_rows(zones)
    if spots is None:
        spots = stored_spots(previous)
    else:
        # Through the stored form, so only valid positions are kept.
        spots = stored_spots(
            {"positions": {str(k): list(v) for k, v in spots.items()}}
        )
    if spots:
        payload["positions"] = {str(k): list(v) for k, v in sorted(spots.items())}
    if step is None:
        if "move_step" in previous:
            payload["move_step"] = move_step(previous)
    else:
        payload["move_step"] = move_step({"move_step": step})
    if far is None:
        far = pan_range(previous)
    else:
        far = pan_range({"pan_range": list(far)})
    if far is not None:
        payload["pan_range"] = list(far)
    if scale is None:
        scale = view_scale(previous)
    else:
        scale = view_scale({"view_scale": [round(n, 4) for n in scale]})
    if scale is not None:
        payload["view_scale"] = list(scale)
    if speed is None:
        speed = motor_speed(previous)
    else:
        speed = motor_speed({"motor_speed": [round(n, 2) for n in speed]})
    if speed is not None:
        payload["motor_speed"] = list(speed)
    if night_pc is None:
        night_pc = night_by_pc(previous)
    if night_pc is True:
        payload["night_pc"] = True
    if frame_rate is None:
        frame_rate = frame_rate_first(previous)
    if frame_rate is not None:
        payload["frame_rate_first"] = frame_rate
    if bias is None:
        bias = arrival_bias(previous)
    else:
        bias = arrival_bias({"arrival_bias": bias})
    if any(bias.values()):
        payload["arrival_bias"] = {key: round(n, 3) for key, n in bias.items()}
    if levels is None:
        levels = night_levels(previous)
    if levels is not None:
        payload["night_levels"] = list(levels)
    if sliders is None:
        kept = slider_values(previous)
    else:
        kept = slider_values({"sliders": sliders})
    if kept is not None:
        payload["sliders"] = kept
    if footage_dir is None:
        folder = footage_choice(previous)
    else:
        folder = footage_choice({"footage_dir": footage_dir})
    if folder is not None:
        payload["footage_dir"] = folder
    if picture_size is None:
        chosen = picture_choice(previous)
    else:
        chosen = picture_choice({"picture_size": picture_size})
    if chosen is not None:
        payload["picture_size"] = chosen
    file.parent.mkdir(parents=True, exist_ok=True)
    _write_whole(file, json.dumps(payload, indent=2) + "\n")


def _write_whole(file: Path, text: str) -> None:
    """Write beside the file, then replace it in one step.

    A crash or a full disk leaves the old file or the new one, never half.
    """
    temp = file.with_name(file.name + ".tmp")
    try:
        with temp.open("w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, file)
    except OSError:
        temp.unlink(missing_ok=True)
        raise
