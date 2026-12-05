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
