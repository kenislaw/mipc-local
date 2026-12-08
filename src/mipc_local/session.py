"""A camera session that can talk only to a LAN address."""

import logging
from datetime import datetime
from urllib.parse import urlparse

from mipc_local.device import (
    DETAIL_CALLS,
    DeviceFacts,
    Overlay,
    clock_set,
    name_set,
    overlay_set,
    parse_clock,
    parse_device,
    parse_overlay,
    redact,
)
from mipc_local.guard import LanOnlyError, assert_lan_host, pin_stream
from mipc_local.hardware import (
    AlarmSetup,
    POSITION_SLOTS,
    HardwareError,
    HardwareState,
    ImageSetup,
    MicSetup,
    MiscSetup,
    MotionSetup,
    SpeakerSetup,
    ack_error,
    alarm_set,
    disk_action,
    disk_set,
    image_get,
    image_set,
    level as check_level,
    mic_set,
    misc_set,
    motion_set,
    parse_hardware,
    parse_points,
    parse_presets,
    position_set,
    preset_set,
    record_task_set,
    replay_open,
    replay_token,
    sess,
    speaker_get,
    speaker_set,
)

JPEG_MAGIC = b"\xff\xd8"
MAX_SNAPSHOT = 8 * 1024 * 1024
REQUEST_TIMEOUT = 8


class SnapshotError(ValueError):
    pass


class StreamError(ValueError):
    pass


class PasswordError(ValueError):
    pass


def _limit_timeout(client, seconds):
    session = getattr(client, "_r", None)
    request = getattr(session, "request", None)
    if request is None:
        return
    session.trust_env = False
    # The client logs the request URL at DEBUG. That URL has the sign-in.
    logging.getLogger("mipc_camera_client").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    def limited(method, url, **kwargs):
        kwargs.setdefault("timeout", seconds)
        kwargs["allow_redirects"] = False
        return request(method, url, **kwargs)

    session.request = limited


def _jpeg(data):
    if not isinstance(data, (bytes, bytearray)) or not bytes(data).startswith(JPEG_MAGIC):
        raise SnapshotError("Camera did not return a JPEG")
    if len(data) > MAX_SNAPSHOT:
        raise SnapshotError("Snapshot is larger than 8 MB")
    return bytes(data)


class Session:
    def __init__(self, host, username, password, client_factory=None, resolver=None):
        if not username or not password:
            raise LanOnlyError("Username and password are required")
        self.host = assert_lan_host(host, resolver=resolver)
        self.username = username
        self.password = password
        self._factory = client_factory
        self._resolver = resolver
        self._client = None
        # None: not asked yet; True: presets; False: older points only.
        self._preset_kind: bool | None = None
        self._mic = None
        self._motion = None
        self._alarm = None

    def __repr__(self):
        return f"Session(host={self.host!r}, username={self.username!r})"

    def connect(self):
        factory = self._factory
        if factory is None:
            from mipc_camera_client import MipcCameraClient

            factory = MipcCameraClient
        client = factory(self.host)
        _limit_timeout(client, REQUEST_TIMEOUT)
        client.login(self.username, self.password)
        self._preset_kind = None
        self._client = client
        return client.get_device_sn()

    def snapshot(self):
        if self._client is None:
            raise SnapshotError("Connect first")
        return _jpeg(self._client.get_image())

    def stream_url(self, token: str = "p0"):
        if self._client is None:
            raise StreamError("Connect first")
        if token not in ("p0", "p1"):
            raise StreamError("Picture size must be main or smaller")
        url = self._client.get_rtmp_stream(token)
        if not isinstance(url, str) or not url:
            raise StreamError("Camera did not return a stream URL")
        parsed = urlparse(url)
        if parsed.scheme != "rtmp" or not parsed.hostname:
            raise StreamError("Camera did not return a stream URL")
        return pin_stream(url, resolver=self._resolver)

    def nudge(self, tilt_x, tilt_y):
        if self._client is None:
            raise SnapshotError("Connect first")
        self._client.control_ptz(tilt_x, tilt_y)

    def set_password(self, old_password: str, new_password: str) -> None:
        if self._client is None:
            raise PasswordError("Connect first")
        if not old_password or not new_password:
            raise PasswordError(
                "Enter the current password and a new password"
            )
        if len(new_password) < 6 or len(new_password) > 32:
            raise PasswordError("New password must be 6 to 32 characters")
        from mipc_camera_client.crypto_helpers import (
            des_encrypt_password_hash,
            hash_password,
        )

        secret = str(self._client.shared_secret)
        serial = self._client.get_device_sn()
        old_hash = des_encrypt_password_hash(
            hash_password(old_password), secret
        )
        new_hash = des_encrypt_password_hash(
            hash_password(new_password), secret
        )
        parsed = self._client.run_rpc(
            "ccm_pwd_set",
            {
                "dsess": 1,
                "dsess_nid": self._client.nid(),
                "dsess_sn": serial,
                "duser": 1,
                "duser_username": serial,
                "duser_old_pwd": old_hash,
                "duser_pwd": new_hash,
                "duser_level": "",
                "duser_guest": 0,
            },
        )
        reason = _password_reason(parsed)
        if reason:
            raise PasswordError(reason)
        self.password = new_password

    def read_hardware(self) -> HardwareState:
        client = self._hardware_client()
        nid = client.nid()
        serial = client.get_device_sn()
        image = self._hardware_rpc(
            client, "ccm_img_get", image_get(nid, serial)
        )
        misc = self._hardware_rpc(client, "ccm_misc_get", sess(nid, serial))
        speaker = self._hardware_rpc(
            client, "ccm_speaker_get", speaker_get(nid, serial)
        )
        mic = self._hardware_rpc(client, "ccm_mic_get", sess(nid, serial))
        disk = self._hardware_rpc(client, "ccm_disk_get", sess(nid, serial))
        motion = self._hardware_rpc(
            client, "ccm_alert_dev_get", sess(nid, serial)
        )
        alarm = self._hardware_rpc(
            client, "ccm_alert_action_get", sess(nid, serial)
        )
        state = parse_hardware(
            image, misc, mic, speaker, disk, motion, alarm
        )
        self._mic = state.mic
        self._motion = state.motion
        self._alarm = state.alarm
        return state

    def set_image(self, image: ImageSetup) -> None:
        client = self._hardware_client()
        self._hardware_rpc(
            client,
            "ccm_img_set",
            image_set(client.nid(), client.get_device_sn(), image),
        )

    def set_misc(self, misc: MiscSetup) -> None:
        client = self._hardware_client()
        self._hardware_rpc(
            client,
            "ccm_misc_set",
            misc_set(client.nid(), client.get_device_sn(), misc),
        )

    def set_speaker(self, speaker: SpeakerSetup) -> None:
        client = self._hardware_client()
        self._hardware_rpc(
            client,
            "ccm_speaker_set",
            speaker_set(client.nid(), client.get_device_sn(), speaker),
        )

    def set_mic(self, level: int, silent: bool) -> None:
        if self._mic is None:
            self.read_hardware()
        current = self._mic
        if current is None:
            raise HardwareError("Camera did not return a microphone")
        updated = MicSetup(
            level=check_level(level),
            silent=1 if silent else 0,
            name=current.name,
            entity_token=current.entity_token,
            uses=current.uses,
            token=current.token,
        )
        client = self._hardware_client()
        self._hardware_rpc(
            client,
            "ccm_mic_set",
            mic_set(client.nid(), client.get_device_sn(), updated),
        )
        self._mic = updated

    def set_motion(
        self, day: int, night: int, track: bool, face: bool
    ) -> None:
        if self._motion is None:
            self.read_hardware()
        current = self._motion
        if not isinstance(current, MotionSetup):
            raise HardwareError("Camera did not return motion")
        updated = MotionSetup(
            day=check_level(day),
            night=check_level(night),
            track=1 if track else 0,
            face=1 if face else 0,
            io_in=current.io_in,
            io_out=current.io_out,
        )
        client = self._hardware_client()
        self._hardware_rpc(
            client,
            "ccm_alert_dev_set",
            motion_set(client.nid(), client.get_device_sn(), updated),
        )
        self._motion = updated

    def set_alarm(self, enabled: bool) -> None:
        if self._alarm is None:
            self.read_hardware()
        current = self._alarm
        if not isinstance(current, AlarmSetup) or not current.actions:
            raise HardwareError("Camera did not return an alarm")
        updated = AlarmSetup(
            enabled=1 if enabled else 0, actions=current.actions
        )
        client = self._hardware_client()
        self._hardware_rpc(
            client,
            "ccm_alert_action_set",
            alarm_set(client.nid(), client.get_device_sn(), updated),
        )
        self._alarm = updated

    def set_record(self, enabled: bool) -> None:
        client = self._hardware_client()
        nid = client.nid()
        serial = client.get_device_sn()
        self._hardware_rpc(
            client, "ccm_disk_ctl", disk_set(nid, serial, enabled)
        )
        self._hardware_rpc(
            client,
            "ccm_record_task_set",
            record_task_set(nid, serial, enabled),
        )

    def set_disk(self, action: str, enabled: bool) -> None:
        client = self._hardware_client()
        self._hardware_rpc(
            client,
            "ccm_disk_ctl",
            disk_action(
                client.nid(),
                client.get_device_sn(),
                action,
                enabled,
            ),
        )

    def record_spans(
        self, start_seconds: float, end_seconds: float
    ) -> dict[str, object]:
        """Read the camera's own record list. Do not open playback."""
        if end_seconds < start_seconds:
            raise HardwareError("Record range is reversed")
        client = self._hardware_client()
        serial = client.get_device_sn()
        data = self._hardware_rpc(
            client,
            "ccm_box_get",
            {
                **sess(client.nid(), serial),
                "dsn": serial,
                "dflag": 8,
                "dstart_time": int(start_seconds * 1000),
                "dend_time": int(end_seconds * 1000),
            },
        )
        return data

    def replay_url(self, cid: object, sid: object) -> str:
        """Open one SD segment. The list call stays record_spans."""
        client = self._hardware_client()
        serial = client.get_device_sn()
        if not isinstance(serial, str) or not serial:
            raise StreamError("Camera did not return a stream URL")
        token = replay_token(serial, cid, sid)
        data = self._hardware_rpc(
            client,
            "ccm_replay",
            replay_open(client.nid(), serial, token),
        )
        url = data.get("url")
        if not isinstance(url, str) or not url:
            raise StreamError("Camera did not return a stream URL")
        parsed = urlparse(url)
        if parsed.scheme != "rtmp" or not parsed.hostname:
            raise StreamError("Camera did not return a stream URL")
        return pin_stream(url, resolver=self._resolver)

    def read_points(self) -> dict[int, tuple[int, int]]:
        return parse_points(self._sess_rpc("ccm_curise_get"))

    def position(
        self, action: str, slot: int
    ) -> dict[int, tuple[int, int]] | frozenset[int]:
        """Send one point action. Return the points stored afterwards.

        Presets come back as a set of ids; older points as a map of
        id to the x and y the camera keeps.
        """
        client = self._hardware_client()
        nid, serial = client.nid(), client.get_device_sn()
        # Checked before any read, so a bad slot sends nothing.
        sent = position_set(nid, serial, action, slot)
        presets = self._presets(client)
        if presets is not None:
            return self._preset(client, action, slot, presets)
        stored = self.read_points()
        if action == "move" and slot not in stored:
            raise HardwareError(f"Position {slot} is not stored. Store it first")
        cleared = False
        if action == "store" and slot in stored:
            # The vendor app never stores over a stored point: clear it.
            self._hardware_rpc(
                client,
                "ccm_curise_set",
                position_set(nid, serial, "delete", slot),
            )
            cleared = True
        try:
            self._hardware_rpc(client, "ccm_curise_set", sent)
        except HardwareError as exc:
            if cleared:
                raise HardwareError(
                    f"Position {slot} was cleared, but the camera did not "
                    f"store the new view ({exc}). Store it again"
                ) from exc
            raise
        if action == "move":
            return stored
        stored = self.read_points()
        if action == "store" and slot not in stored:
            raise HardwareError(f"Camera did not keep position {slot}")
        return stored

    def _presets(self, client) -> frozenset[int] | None:
        """Stored presets, or None when the camera has no preset call.

        Asked once per session. A refusal, or an answer without a list,
        means the older points (#128). No answer at all is raised, so a
        later try can ask again.
        """
        if self._preset_kind is False:
            return None
        try:
            data = self._hardware_rpc(
                client,
                "ccm_preset_pos_ctrl",
                preset_set(client.nid(), client.get_device_sn(), "get", 1),
            )
        except HardwareError:
            if self._preset_kind:
                # Presets answered before: this refusal is about now.
                raise
            self._preset_kind = False
            return None
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if not isinstance(status, int) or self._preset_kind:
                raise
            # The camera answered, for example 404 for an unknown call.
            self._preset_kind = False
            return None
        found = parse_presets(data)
        if found is None and self._preset_kind:
            raise HardwareError("Camera did not return its presets")
        self._preset_kind = found is not None
        return found

    def stored_positions(self) -> frozenset[int]:
        """The slots that hold a position, by whichever call the camera has."""
        client = self._hardware_client()
        presets = self._presets(client)
        if presets is not None:
            return frozenset(n for n in presets if n <= POSITION_SLOTS)
        return frozenset(n for n in self.read_points() if n <= POSITION_SLOTS)

    def _preset(self, client, action: str, slot: int, found: frozenset[int]):
        nid, serial = client.nid(), client.get_device_sn()
        if action == "move":
            if slot not in found:
                raise HardwareError(f"Position {slot} is not stored. Store it first")
            self._hardware_rpc(
                client, "ccm_preset_pos_ctrl", preset_set(nid, serial, "goto", slot)
            )
            return found
        if action == "delete":
            self._hardware_rpc(
                client, "ccm_preset_pos_ctrl", preset_set(nid, serial, "del", slot)
            )
        else:
            cleared = False
            if slot in found:
                self._hardware_rpc(
                    client, "ccm_preset_pos_ctrl", preset_set(nid, serial, "del", slot)
                )
                cleared = True
            try:
                self._hardware_rpc(
                    client, "ccm_preset_pos_ctrl", preset_set(nid, serial, "add", slot)
                )
            except HardwareError as exc:
                if cleared:
                    raise HardwareError(
                        f"Position {slot} was cleared, but the camera did not "
                        f"store the new view ({exc}). Store it again"
                    ) from exc
                raise
        stored = self._presets(client) or frozenset()
        if action == "store" and slot not in stored:
            raise HardwareError(f"Camera did not keep position {slot}")
        return stored

    def read_device(self) -> DeviceFacts:
        return parse_device(self._sess_rpc("ccm_dev_info_get"))

    def read_clock(self) -> datetime:
        return parse_clock(self._sess_rpc("ccm_date_get"))

    def set_clock(self, now: datetime) -> None:
        client = self._hardware_client()
        self._hardware_rpc(
            client,
            "ccm_date_set",
            clock_set(client.nid(), client.get_device_sn(), now),
        )

    def read_overlay(self) -> Overlay:
        return parse_overlay(self._sess_rpc("ccm_osd_get"))

    def set_overlay(self, overlay: Overlay) -> None:
        client = self._hardware_client()
        self._hardware_rpc(
            client,
            "ccm_osd_set",
            overlay_set(client.nid(), client.get_device_sn(), overlay),
        )

    def set_name(self, name: str) -> None:
        client = self._hardware_client()
        self._hardware_rpc(
            client,
            "ccm_nick_set",
            name_set(client.nid(), client.get_device_sn(), name),
        )

    def restart(self) -> None:
        self._sess_rpc("ccm_reboot")

    def read_details(self) -> dict[str, object]:
        """The camera's answers to read calls, private fields removed."""
        client = self._hardware_client()
        serial = str(client.get_device_sn() or "")
        if not serial:
            # Without it nothing could be replaced in free text.
            raise HardwareError("Camera did not return its serial")
        found: dict[str, object] = {}
        stopped = False
        for name, extra in DETAIL_CALLS:
            if stopped:
                found[name] = {"not_read": "an earlier call got no answer"}
                continue
            data = {**sess(client.nid(), serial), **extra}
            try:
                found[name] = self._hardware_rpc(client, name, data)
            except HardwareError as exc:
                # The camera answered and refused: its reason is a code.
                found[name] = {"refused": str(exc)}
            except Exception as exc:
                # Transport errors carry the request URL: address, session
                # id and serial. Keep the kind or the HTTP status only.
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if isinstance(status, int):
                    # The camera answered, for example 404 for a call
                    # this firmware lacks: go on with the next call.
                    found[name] = {"http_status": status}
                    continue
                # No answer: stop, or a camera that is gone would hold
                # the lock for every call.
                found[name] = {"no_answer": type(exc).__name__}
                stopped = True
        cleaned = redact(found, serial)
        assert isinstance(cleaned, dict)
        return cleaned

    def _sess_rpc(self, name: str) -> dict:
        client = self._hardware_client()
        return self._hardware_rpc(
            client, name, sess(client.nid(), client.get_device_sn())
        )

    def _hardware_client(self):
        if self._client is None:
            raise HardwareError("Connect first")
        return self._client

    def _hardware_rpc(self, client, name: str, data: dict):
        parsed = client.run_rpc(name, data)
        reason = ack_error(parsed)
        if reason:
            raise HardwareError(reason)
        data_out = parsed.get("data")
        if not isinstance(data_out, dict):
            raise HardwareError("Camera did not answer")
        return data_out


def _password_reason(parsed: dict) -> str:
    data = parsed.get("data")
    if not isinstance(data, dict):
        return "Camera did not confirm the password"
    result = data.get("result")
    if isinstance(result, str) and result:
        return result
    ret = data.get("ret")
    if isinstance(ret, dict):
        text = (
            ret.get("result")
            or ret.get("reason")
            or ret.get("sub")
            or ret.get("code")
            or ""
        )
        return str(text)
    if result == "":
        return ""
    return "Camera did not confirm the password"
