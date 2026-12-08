"""Camera parts outside the main window: device facts, clock, overlay.

Field names come from the vendor protocol definition that ships in the
vendor Android app (``res/raw/mipc_pdef``). None of these calls has run
against this camera yet, so every read is optional and every refusal is
shown with the camera's own text.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

from mipc_local.hardware import HardwareError, _flatten, sess

NAME_MAX = 32
OVERLAY_TEXT_MAX = 32
# Facts shown in the window. The serial and hardware id are left out.
DEVICE_FIELDS = (
    ("mfc", "Maker"),
    ("model", "Model"),
    ("img_ver", "Firmware"),
    ("bimg_ver", "Base firmware"),
    ("os", "Chip"),
    ("sensor", "Sensor"),
    ("wifi", "Wi-Fi chip"),
)


@dataclass(frozen=True)
class DeviceFacts:
    nick: str
    facts: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Overlay:
    date: bool
    time: bool
    hour12: bool
    weekday: bool
    text_on: bool
    text: str
    raw: dict[str, object]


def _text(value: object) -> str:
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return str(value).strip()
    return ""


def _flag(value: object) -> bool:
    return value in (1, "1", True)


def parse_device(data: object) -> DeviceFacts:
    if not isinstance(data, dict):
        raise HardwareError("Camera did not return device facts")
    facts = tuple(
        (label, _text(data.get(key)))
        for key, label in DEVICE_FIELDS
        if _text(data.get(key))
    )
    if not facts:
        raise HardwareError("Camera did not return device facts")
    return DeviceFacts(nick=_text(data.get("nick")), facts=facts)


def parse_clock(data: object) -> datetime:
    """The camera's UTC time from ``ccm_date_get``."""
    utc = data.get("utc_date") if isinstance(data, dict) else None
    day = utc.get("date") if isinstance(utc, dict) else None
    clock = utc.get("time") if isinstance(utc, dict) else None
    if not isinstance(day, dict) or not isinstance(clock, dict):
        raise HardwareError("Camera did not return its clock")
    try:
        return datetime(
            int(day["year"]),
            int(day["mon"]),
            int(day["day"]),
            int(clock["hour"]),
            int(clock["min"]),
            int(clock["sec"]),
            tzinfo=timezone.utc,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise HardwareError("Camera did not return its clock") from exc


def clock_set(nid: str, serial: str, now: datetime) -> dict[str, object]:
    """Set the camera clock to ``now`` in UTC.

    The time zone and daylight saving fields are left out, so the
    camera keeps its own. Their expected format is not known.
    """
    if now.tzinfo is None:
        raise HardwareError("Clock time needs a time zone")
    utc = now.astimezone(timezone.utc)
    nested: dict[str, object] = {
        "sess": {"nid": nid, "sn": serial},
        "type": "Manual",
        "utc_date": {
            "time": {"hour": utc.hour, "min": utc.minute, "sec": utc.second},
            "date": {"year": utc.year, "mon": utc.month, "day": utc.day},
        },
    }
    return dict(_flatten(nested))


def clock_offset(camera: datetime, pc: datetime) -> int:
    """Seconds the camera is ahead of this PC. Negative is behind."""
    return round((camera - pc).total_seconds())


def offset_text(seconds: int) -> str:
    if abs(seconds) <= 2:
        return "Camera clock matches this PC"
    side = "ahead of" if seconds > 0 else "behind"
    span = abs(seconds)
    if span < 120:
        amount = f"{span} s"
    elif span < 7200:
        amount = f"{span // 60} min"
    else:
        amount = f"{span / 3600:.1f} h"
    return f"Camera clock is {amount} {side} this PC"


def _plain(value: object) -> object:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    raise HardwareError("Camera did not return the picture text")


def parse_overlay(data: object) -> Overlay:
    osd = data.get("osd") if isinstance(data, dict) else None
    if not isinstance(osd, dict):
        raise HardwareError("Camera did not return the picture text")
    raw = _plain(osd)
    if not isinstance(raw, dict):
        raise HardwareError("Camera did not return the picture text")
    date = raw.get("date")
    if not isinstance(date, dict):
        date = {}
    return Overlay(
        date=_flag(date.get("date_enable")),
        time=_flag(date.get("time_enable")),
        hour12=_flag(date.get("enable_12h")),
        weekday=_flag(raw.get("week")),
        text_on=_flag(raw.get("text_enable")),
        text=_text(raw.get("text")),
        raw=raw,
    )


def _plain_text(value: str, limit: int, what: str) -> str:
    text = value.strip()
    if len(text) > limit:
        raise HardwareError(f"{what} must be at most {limit} characters")
    if any(not char.isprintable() for char in text):
        raise HardwareError(f"{what} must be plain text")
    return text


def overlay_set(
    nid: str, serial: str, overlay: Overlay
) -> dict[str, object]:
    """Send the overlay the camera returned, with the chosen parts changed.

    Fields this viewer does not show, such as the date format and the
    logo switch, go back as the camera sent them.
    """
    osd = dict(overlay.raw)
    date = osd.get("date")
    date = dict(date) if isinstance(date, dict) else {}
    date["date_enable"] = 1 if overlay.date else 0
    date["time_enable"] = 1 if overlay.time else 0
    date["enable_12h"] = 1 if overlay.hour12 else 0
    osd["date"] = date
    osd["week"] = 1 if overlay.weekday else 0
    osd["text_enable"] = 1 if overlay.text_on else 0
    osd["text"] = _plain_text(overlay.text, OVERLAY_TEXT_MAX, "Picture text")
    nested: dict[str, object] = {
        "sess": {"nid": nid, "sn": serial},
        "osd": osd,
    }
    return dict(_flatten(nested))


def name_set(nid: str, serial: str, name: str) -> dict[str, object]:
    text = _plain_text(name, NAME_MAX, "Camera name")
    if not text:
        raise HardwareError("Camera name is empty")
    return {**sess(nid, serial), "dnick": text}


# Read calls only. No network read: the house network name must not
# reach a file the owner may attach to an issue.
DETAIL_CALLS = (
    ("ccm_cap_get", {}),
    ("ccm_motion_mask_get", {}),
    ("ccm_record_task_get", {}),
    ("ccm_schedule_get", {}),
    ("ccm_ntp_get", {}),
    ("ccm_curise_get", {}),
    ("ccm_osd_get", {}),
    ("ccm_date_get", {}),
    ("ccm_dev_info_get", {}),
    ("ccm_img_get", {"dtoken": "vs0"}),
    ("ccm_misc_get", {}),
    ("ccm_alert_dev_get", {}),
    ("ccm_alert_action_get", {}),
    # Pan/tilt ranges, a home position and auxiliary commands, if any.
    ("ccm_ptz_nodes_get", {}),
)
PRIVATE_KEYS = frozenset(
    (
        "sn",
        "dev_id",
        "nid",
        "mac",
        "ip",
        "dns",
        "gw",
        "gateway",
        "ssid",
        "key",
        "psk",
        "pwd",
        "pass",
        "passwd",
        "password",
        "user",
        "username",
        "local_ip",
        # NTP servers, and text the owner typed: a house name can be there.
        "sys",
        "nick",
        "text",
    )
)
# A key or pair name that contains one of these is private too, so
# "wifi_mac" or "ssid0" goes with "mac" and "ssid".
PRIVATE_PARTS = ("mac", "ssid", "passw", "psk", "mail", "phone")


def _private(name: object) -> bool:
    text = str(name).lower()
    return text in PRIVATE_KEYS or any(part in text for part in PRIVATE_PARTS)


def redact(value: object, serial: str) -> object:
    """Copy of a camera answer without private fields.

    A private key (PRIVATE_KEYS, or a name containing PRIVATE_PARTS) is
    dropped wherever it appears, and so is a name/value pair
    (``{"n": ..., "v": ...}``) whose name is private. Any other text
    that contains the serial has it replaced. This is a deny list: the
    owner should still read the file before sharing it.
    """
    if isinstance(value, dict):
        return {
            str(key): redact(item, serial)
            for key, item in value.items()
            if not _private(key)
        }
    if isinstance(value, list):
        return [
            redact(item, serial)
            for item in value
            if not (isinstance(item, dict) and _private(item.get("n", "")))
        ]
    if isinstance(value, str) and serial and serial in value:
        return value.replace(serial, "[serial]")
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)
