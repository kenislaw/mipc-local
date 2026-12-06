"""Controls the camera parts the vendor page can read and set.

Night vision is the picture mode. ``day`` is off and ``night`` is on.
Power frequency 0 is 60 Hz. Power frequency 1 is 50 Hz.
"""

from dataclasses import dataclass

LEVEL_MAX = 100
NIGHT_MODES = ("auto", "day", "night")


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
class HardwareState:
    image: ImageSetup
    misc: MiscSetup
    mic: MicSetup
    speaker: SpeakerSetup
    disk: DiskSetup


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


def parse_hardware(
    image: object,
    misc: object,
    mic: object,
    speaker: object,
    disk: object,
) -> HardwareState:
    return HardwareState(
        image=parse_image(image),
        misc=parse_misc(misc),
        mic=parse_mic(mic),
        speaker=parse_speaker(speaker),
        disk=parse_disk(disk),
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
