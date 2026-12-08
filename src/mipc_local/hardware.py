"""Controls the camera parts the vendor page can read and set.

Night vision is the picture mode. ``day`` is off and ``night`` is on.
Power frequency 0 is 60 Hz. Power frequency 1 is 50 Hz.
"""

from dataclasses import dataclass

LEVEL_MAX = 100
NIGHT_MODES = ("auto", "day", "night")
IO_MODES = ("Open", "Close")


class HardwareError(ValueError):
    pass


@dataclass(frozen=True)
class ImageSetup:
    mode: str
    brightness: int
    contrast: int
    saturation: int
    sharpness: int


@dataclass(frozen=True)
class MiscSetup:
    flip: int
    power_freq: int


@dataclass(frozen=True)
class MicSetup:
    level: int
    silent: int
    name: str
    entity_token: str
    uses: int
    token: str


@dataclass(frozen=True)
class SpeakerSetup:
    level: int


@dataclass(frozen=True)
class DiskSetup:
    present: bool
    enabled: bool
    size_mb: int
    free_mb: int


@dataclass(frozen=True)
class MotionSetup:
    day: int
    night: int
    track: int
    face: int
    io_in: str
    io_out: str


@dataclass(frozen=True)
class AlarmSetup:
    enabled: int
    actions: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class HardwareState:
    image: ImageSetup
    misc: MiscSetup
    mic: MicSetup
    speaker: SpeakerSetup
    disk: DiskSetup
    motion: MotionSetup
    alarm: AlarmSetup


def night_mode(value: str) -> str:
    if value not in NIGHT_MODES:
        raise HardwareError("Night vision must be auto, off, or on")
    return value


def _number(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def level(value: object) -> int:
    number = _number(value)
    if number is None or number < 0 or number > LEVEL_MAX:
        raise HardwareError("Level must be 0 to 100")
    return number


def _shown_level(value: object) -> int:
    number = _number(value)
    if number is None:
        return 0
    return max(0, min(LEVEL_MAX, number))


def _count(value: object) -> int:
    number = _number(value)
    if number is None or number < 0:
        return 0
    return number


def _bit(value: object) -> int:
    if value in (1, "1", True):
        return 1
    return 0


def sess(nid: str, serial: str) -> dict[str, object]:
    return {"dsess": 1, "dsess_nid": nid, "dsess_sn": serial}


def image_get(nid: str, serial: str) -> dict[str, object]:
    return {**sess(nid, serial), "dtoken": "vs0"}


def image_set(
    nid: str, serial: str, image: ImageSetup
) -> dict[str, object]:
    # dreset 0 keeps the current picture. 1 would load factory values.
    return {
        **image_get(nid, serial),
        "dconf": 1,
        "dconf_brightness": level(image.brightness),
        "dconf_contrast": level(image.contrast),
        "dconf_color_saturation": level(image.saturation),
        "dconf_sharpness": level(image.sharpness),
        "dconf_mode": night_mode(image.mode),
        "dreset": 0,
    }


def misc_set(
    nid: str, serial: str, misc: MiscSetup
) -> dict[str, object]:
    if misc.flip not in (0, 1) or misc.power_freq not in (0, 1):
        raise HardwareError("Flip and power frequency must be on or off")
    return {
        **sess(nid, serial),
        "dinfo": 1,
        "dinfo_flip": misc.flip,
        "dinfo_power_freq": misc.power_freq,
    }


def speaker_get(nid: str, serial: str) -> dict[str, object]:
    return {**sess(nid, serial), "dtoken": "ao0"}


def speaker_set(
    nid: str, serial: str, speaker: SpeakerSetup
) -> dict[str, object]:
    return {
        **speaker_get(nid, serial),
        "dconf": 1,
        "dconf_token": "ao0",
        "dconf_level": level(speaker.level),
        "dforce_persistence": 1,
    }


def mic_set(nid: str, serial: str, mic: MicSetup) -> dict[str, object]:
    if not mic.name or not mic.token:
        raise HardwareError("Camera did not return a microphone")
    return {
        **sess(nid, serial),
        "dconf": 1,
        "dconf_entity": 1,
        "dconf_entity_name": mic.name,
        "dconf_entity_token": mic.entity_token,
        "dconf_entity_use_counts": mic.uses,
        "dconf_token": mic.token,
        "dconf_silent": 1 if mic.silent else 0,
        "dconf_level": level(mic.level),
        "dforce_persistence": 1,
    }


def record_task_set(
    nid: str, serial: str, enabled: bool
) -> dict[str, object]:
    # full_time is the vendor continuous schedule. There is no file length.
    bit = 1 if enabled else 0
    return {
        **sess(nid, serial),
        "dtask": 1,
        "dtask_sch": 1,
        "dtask_sch_enable": bit,
        "dtask_sch_full_time": bit,
    }


def disk_set(nid: str, serial: str, enabled: bool) -> dict[str, object]:
    # An empty type asks the camera to keep the card. It does not format it.
    return {
        **sess(nid, serial),
        "dtoken": "sd",
        "dtype": "",
        "dconf": 1,
        "dconf_enable": 1 if enabled else 0,
    }


def disk_action(
    nid: str, serial: str, action: str, enabled: bool
) -> dict[str, object]:
    # The page sends these four types. Record on/off stays disk_set.
    if action not in ("format", "repair", "mount", "umount"):
        raise HardwareError("Unknown SD action")
    return {
        **sess(nid, serial),
        "dtoken": "sd",
        "dtype": action,
        "dconf": 1,
        "dconf_enable": 1 if enabled else 0,
    }


def _token_part(value: object) -> str:
    if isinstance(value, bool) or isinstance(value, float):
        raise HardwareError("Replay token is not a card segment")
    if isinstance(value, int):
        if value < 0:
            raise HardwareError("Replay token is not a card segment")
        return str(value)
    if isinstance(value, str):
        text = value.strip()
        if text.startswith(("0x", "0X")):
            hexes = text[2:]
            allowed = "0123456789abcdefABCDEF"
            if not hexes or any(char not in allowed for char in hexes):
                raise HardwareError(
                    "Replay token is not a card segment"
                )
            return text
        if not text or any(not char.isalnum() for char in text):
            raise HardwareError("Replay token is not a card segment")
        return text
    raise HardwareError("Replay token is not a card segment")


def replay_token(serial: str, cid: object, sid: object) -> str:
    """Page token is the serial, the cluster id, and the segment id."""
    token = "_".join(
        (_token_part(serial), _token_part(cid), _token_part(sid))
    )
    if len(token) > 80:
        raise HardwareError("Replay token is not a card segment")
    return token


def replay_open(nid: str, serial: str, token: str) -> dict[str, object]:
    # The page playback call. The live picture call stays ccm_play.
    parts = token.split("_")
    if len(parts) != 3:
        raise HardwareError("Replay token is not a card segment")
    if token != replay_token(parts[0], parts[1], parts[2]):
        raise HardwareError("Replay token is not a card segment")
    return {
        **sess(nid, serial),
        "dsetup": 1,
        "dsetup_stream": "RTP_Unicast",
        "dsetup_trans": 1,
        "dsetup_trans_proto": "rtmp",
        "dtoken": token,
    }


POSITION_SLOTS = 4
PRESET_COMMANDS = ("add", "del", "goto", "get")
POSITION_ACTIONS = ("move", "store", "delete")


def position_set(
    nid: str, serial: str, action: str, slot: int
) -> dict[str, object]:
    """Go to, store, or delete a pan/tilt point (vendor ``ccm_curise_set``).

    Slots are 1 to 4 on screen and on the camera. The vendor app numbers
    its 8 points from 1 and never sends 0 (#126).
    """
    if action not in POSITION_ACTIONS:
        raise HardwareError("Unknown position action")
    if isinstance(slot, bool) or not isinstance(slot, int):
        raise HardwareError("Position must be 1 to 4")
    if slot < 1 or slot > POSITION_SLOTS:
        raise HardwareError("Position must be 1 to 4")
    return {**sess(nid, serial), "dtype": action, "dindex": slot}


def parse_points(data: object) -> dict[int, tuple[int, int]]:
    """The stored point numbers, each with the x and y the camera keeps."""
    info = data.get("curise_info") if isinstance(data, dict) else None
    points = info.get("points") if isinstance(info, dict) else None
    if not isinstance(points, list):
        return {}
    return {
        point["index"]: (
            _number(point.get("x")) or 0,
            _number(point.get("y")) or 0,
        )
        for point in points
        if isinstance(point, dict)
        and isinstance(point.get("index"), int)
        and not isinstance(point.get("index"), bool)
        and _bit(point.get("enable"))
    }


def _io_mode(value: str) -> str:
    if value not in IO_MODES:
        raise HardwareError("Camera did not return an input mode")
    return value


def motion_set(
    nid: str, serial: str, motion: MotionSetup
) -> dict[str, object]:
    # Debounce, PIR, and sound level do not change on this camera.
    if motion.track not in (0, 1) or motion.face not in (0, 1):
        raise HardwareError("Tracking and face detection must be on or off")
    return {
        **sess(nid, serial),
        "dconf": 1,
        "dconf_io_in_mode": _io_mode(motion.io_in),
        "dconf_io_out_mode": _io_mode(motion.io_out),
        "dconf_motion_level": level(motion.day),
        "dconf_motion_level_night": level(motion.night),
        "dconf_motion_track_switch": motion.track,
        "dconf_face_detect_switch": motion.face,
    }


def _flatten(obj: object, prefix: str = "") -> list[tuple[str, object]]:
    parts: list[tuple[str, object]] = []
    if isinstance(obj, list):
        parts.append((prefix + "__x_countz_", len(obj)))
    items = (
        list(obj.items())
        if isinstance(obj, dict)
        else list(enumerate(obj))
    )
    for key, value in items:
        name = str(key)
        zero = name == "0"
        if prefix == "":
            path = "" if zero else "d" + name
        else:
            path = prefix if zero else prefix + "_" + name
        if isinstance(value, (dict, list)):
            if not isinstance(value, list):
                parts.append((path, 1))
            parts.extend(_flatten(value, path))
        else:
            parts.append((path, value))
    return parts


def preset_set(
    nid: str, serial: str, command: str, slot: int
) -> dict[str, object]:
    """A preset position call (vendor ``ccm_preset_pos_ctrl``).

    The vendor app's newer live view stores positions this way, with ids
    from 1 and a name. Its older points (``ccm_curise_set``) keep x 0,
    y 0 on this camera, so Go there goes nowhere (#128).
    """
    if command not in PRESET_COMMANDS:
        raise HardwareError("Unknown preset command")
    if isinstance(slot, bool) or not isinstance(slot, int):
        raise HardwareError("Position must be 1 to 4")
    if slot < 1 or slot > POSITION_SLOTS:
        raise HardwareError("Position must be 1 to 4")
    nested: dict[str, object] = {
        "sess": {"nid": nid, "sn": serial},
        "cmd": command,
        "infos": {"info": [{"id": slot, "nick": f"Position {slot}"}]},
    }
    return dict(_flatten(nested))


def parse_presets(data: object) -> frozenset[int] | None:
    """Stored preset ids, or None when the answer has no preset list."""
    infos = data.get("infos") if isinstance(data, dict) else None
    if not isinstance(infos, dict):
        return None
    items = infos.get("info")
    if not isinstance(items, list):
        return frozenset()
    return frozenset(
        item["id"]
        for item in items
        if isinstance(item, dict)
        and isinstance(item.get("id"), int)
        and not isinstance(item.get("id"), bool)
        and item["id"] > 0
    )


def alarm_set(
    nid: str, serial: str, alarm: AlarmSetup
) -> dict[str, object]:
    if alarm.enabled not in (0, 1):
        raise HardwareError("Alarm must be on or off")
    if not alarm.actions:
        raise HardwareError("Camera did not return an alarm")
    nested: dict[str, object] = {
        "sess": {"nid": nid, "sn": serial},
        "enable": alarm.enabled,
        "actions": [dict(item) for item in alarm.actions],
    }
    return dict(_flatten(nested))


def ack_error(parsed: object) -> str:
    if not isinstance(parsed, dict):
        return "Camera did not answer"
    data = parsed.get("data")
    if not isinstance(data, dict):
        return "Camera did not answer"
    ret = data.get("ret")
    if not isinstance(ret, dict):
        return ""
    text = ret.get("reason") or ret.get("code") or ret.get("sub") or ""
    return str(text)


def parse_image(data: object) -> ImageSetup:
    conf = data.get("conf") if isinstance(data, dict) else None
    if not isinstance(conf, dict):
        raise HardwareError("Camera did not return the picture setup")
    mode = str(conf.get("mode") or "auto")
    if mode not in NIGHT_MODES:
        mode = "auto"
    return ImageSetup(
        mode=mode,
        brightness=_shown_level(conf.get("brightness")),
        contrast=_shown_level(conf.get("contrast")),
        saturation=_shown_level(conf.get("color_saturation")),
        sharpness=_shown_level(conf.get("sharpness")),
    )


def parse_misc(data: object) -> MiscSetup:
    info = data.get("info") if isinstance(data, dict) else None
    if not isinstance(info, dict):
        raise HardwareError("Camera did not return the picture setup")
    return MiscSetup(
        flip=_bit(info.get("flip")),
        power_freq=_bit(info.get("power_freq")),
    )


def parse_mic(data: object) -> MicSetup:
    conf = data.get("conf") if isinstance(data, dict) else None
    if not isinstance(conf, list) or not conf:
        raise HardwareError("Camera did not return a microphone")
    item = conf[0]
    if not isinstance(item, dict):
        raise HardwareError("Camera did not return a microphone")
    entity = item.get("entity")
    if not isinstance(entity, dict):
        entity = {}
    return MicSetup(
        level=_shown_level(item.get("level")),
        silent=_bit(item.get("silent")),
        name=str(entity.get("name") or ""),
        entity_token=str(entity.get("token") or ""),
        uses=_count(entity.get("use_counts")),
        token=str(item.get("token") or ""),
    )


def parse_speaker(data: object) -> SpeakerSetup:
    conf = data.get("conf") if isinstance(data, dict) else None
    if not isinstance(conf, dict):
        raise HardwareError("Camera did not return a speaker")
    return SpeakerSetup(level=_shown_level(conf.get("level")))


def parse_disk(data: object) -> DiskSetup:
    disks = data.get("disks") if isinstance(data, dict) else None
    if not isinstance(disks, list) or not disks:
        return DiskSetup(False, False, 0, 0)
    disk = disks[0]
    if not isinstance(disk, dict):
        return DiskSetup(False, False, 0, 0)
    try:
        size = int(disk.get("size") or 0)
        free = int(disk.get("available_size") or 0)
    except (TypeError, ValueError):
        size = 0
        free = 0
    present = disk.get("stat") == "mount" or size > 0
    conf = disk.get("conf")
    enabled = isinstance(conf, dict) and bool(conf.get("enable"))
    if not present:
        return DiskSetup(False, False, 0, 0)
    return DiskSetup(True, enabled, max(0, size), max(0, free))


def _shown_io(value: object) -> str:
    text = str(value or "")
    if text not in IO_MODES:
        raise HardwareError("Camera did not return an input mode")
    return text


def parse_motion(data: object) -> MotionSetup:
    conf = data.get("conf") if isinstance(data, dict) else None
    if not isinstance(conf, dict):
        raise HardwareError("Camera did not return motion")
    return MotionSetup(
        day=_shown_level(conf.get("motion_level")),
        night=_shown_level(conf.get("motion_level_night")),
        track=_bit(conf.get("motion_track_switch")),
        face=_bit(conf.get("face_detect_switch")),
        io_in=_shown_io(conf.get("io_in_mode")),
        io_out=_shown_io(conf.get("io_out_mode")),
    )


def _plain(value: object) -> object:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    raise HardwareError("Camera did not return an alarm")


def parse_alarm(data: object) -> AlarmSetup:
    if not isinstance(data, dict):
        raise HardwareError("Camera did not return an alarm")
    raw = data.get("actions")
    if not isinstance(raw, list) or not raw:
        raise HardwareError("Camera did not return an alarm")
    actions: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("name"):
            raise HardwareError("Camera did not return an alarm")
        copied = _plain(item)
        if not isinstance(copied, dict):
            raise HardwareError("Camera did not return an alarm")
        actions.append(copied)
    return AlarmSetup(
        enabled=_bit(data.get("enable")), actions=tuple(actions)
    )


def parse_hardware(
    image: object,
    misc: object,
    mic: object,
    speaker: object,
    disk: object,
    motion: object,
    alarm: object,
) -> HardwareState:
    return HardwareState(
        image=parse_image(image),
        misc=parse_misc(misc),
        mic=parse_mic(mic),
        speaker=parse_speaker(speaker),
        disk=parse_disk(disk),
        motion=parse_motion(motion),
        alarm=parse_alarm(alarm),
    )


def flicker_label(power_freq: int) -> str:
    return "50 Hz" if power_freq else "60 Hz"


def flicker_value(label: str) -> int:
    if label == "50 Hz":
        return 1
    if label == "60 Hz":
        return 0
    raise HardwareError("Power frequency must be 50 Hz or 60 Hz")


def disk_text(disk: DiskSetup) -> str:
    if not disk.present:
        return "No SD card"
    return (
        f"SD card: {_size(disk.free_mb)} free of {_size(disk.size_mb)}"
    )


def _size(mb: int) -> str:
    if mb < 1024:
        return f"{mb} MB"
    return f"{mb / 1024:.1f} GB"
