"""A camera session that can talk only to a LAN address."""

from urllib.parse import urlparse

from mipc_local.guard import LanOnlyError, assert_lan_host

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
        self._client = client
        return client.get_device_sn()

    def snapshot(self):
        if self._client is None:
            raise SnapshotError("Connect first")
        return _jpeg(self._client.get_image())

    def stream_url(self):
        if self._client is None:
            raise StreamError("Connect first")
        url = self._client.get_rtmp_stream()
        if not isinstance(url, str) or not url:
            raise StreamError("Camera did not return a stream URL")
        host = urlparse(url).hostname
        if not host:
            raise StreamError("Stream URL has no host")
        assert_lan_host(host, resolver=self._resolver)
        return url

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
