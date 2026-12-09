"""LAN page for the same controls as the window. No footage list.

Open http://<this PC>:<port> from a browser on this network.
The page asks for the camera password. It does not store it.
"""

import hmac
import html
import ipaddress
import json
import secrets
import socket
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from mipc_local.guard import LanOnlyError, assert_lan_host
from mipc_local.hardware import POSITION_SLOTS

WEB_PORT = 8780
_SESSION_S = 12 * 60 * 60
_BODY_LIMIT = 4096


def client_ok(ip: str) -> bool:
    try:
        assert_lan_host(ip)
    except LanOnlyError:
        return False
    return True


def host_ok(header: str | None) -> bool:
    """Accept localhost or a LAN IPv4 address in the Host header.

    A page on another site can point its own name at this PC (DNS
    rebinding). Its requests then carry that name, so names are refused.
    """
    if not header:
        return False
    name = header.strip()
    if name.count(":") == 1:
        name = name.split(":", 1)[0]
    if name.lower() == "localhost":
        return True
    try:
        ipaddress.IPv4Address(name)
    except ValueError:
        return False
    return client_ok(name)


def lan_urls(port: int) -> tuple[str, ...]:
    """Browser addresses on this PC. Public addresses are left out."""
    found = [f"http://127.0.0.1:{port}"]
    names = []
    try:
        names.append(socket.gethostname())
        names.append(socket.getfqdn())
    except socket.gaierror:
        names = []
    for name in names:
        try:
            packed = socket.gethostbyname_ex(name)[2]
        except socket.gaierror:
            continue
        for ip in packed:
            if not client_ok(ip) or ip.startswith("127."):
                continue
            url = f"http://{ip}:{port}"
            if url not in found:
                found.append(url)
    return tuple(found)


# Five wrong passwords, then ten seconds with none tried.
_TRIES = 5
_WAIT_S = 10.0


class Gate:
    """Short browser sessions. The token is not the camera password."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._until: dict[str, float] = {}
        self._csrf: dict[str, str] = {}
        self._fails = 0
        self._trying = 0
        self._wait_until = 0.0

    def begin(self, now: float) -> bool:
        """Reserve one password try, or refuse it.

        The check and the count are one step under the lock: a burst of
        parallel tries all passed a separate check before any failure was
        counted, so 200 at once got about 16 to 127 guesses through, not
        5 (audit, #181). Tries still running count against the five.
        """
        with self._lock:
            if now < self._wait_until or self._fails + self._trying >= _TRIES:
                return False
            self._trying += 1
            return True

    def finish(self, now: float, ok: bool) -> None:
        """End a try begun with begin(): a wrong one counts."""
        with self._lock:
            self._trying = max(0, self._trying - 1)
            if ok:
                self._fails = 0
                return
            self._fails += 1
            if self._fails >= _TRIES:
                self._wait_until = now + _WAIT_S
                self._fails = 0

    def open(self, now: float) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        with self._lock:
            self._until[token] = now + _SESSION_S
            self._csrf[token] = csrf
        return token, csrf

    def close(self, token: str) -> None:
        with self._lock:
            self._until.pop(token, None)
            self._csrf.pop(token, None)

    def close_all(self) -> None:
        """End every browser session, for a reconnect or a new password."""
        with self._lock:
            self._until.clear()
            self._csrf.clear()

    def csrf_for(self, token: str, now: float) -> str | None:
        with self._lock:
            end = self._until.get(token)
            if end is None or end < now:
                self._until.pop(token, None)
                self._csrf.pop(token, None)
                return None
            return self._csrf.get(token)

    def allow(self, token: str, csrf: str, now: float) -> bool:
        saved = self.csrf_for(token, now)
        if saved is None or not csrf:
            return False
        return hmac.compare_digest(saved, csrf)


def _cookie_token(header: str | None, name: str = "mipc") -> str:
    if not header:
        return ""
    for part in header.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key == name:
            return value
    return ""


def _fields(body: bytes) -> dict[str, str]:
    parsed = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return {key: values[-1] for key, values in parsed.items()}


def _page(title: str, body: str) -> bytes:
    text = (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width\">"
        f"<title>{html.escape(title)}</title>"
        "<style>body{font-family:sans-serif;margin:16px}"
        "form{margin:6px 0}img{max-width:100%;background:#111}"
        "section{margin:12px 0}</style></head><body>"
        f"<h1>{html.escape(title)}</h1>{body}</body></html>"
    )
    return text.encode("utf-8")


def login_page(note: str, token: str) -> bytes:
    body = (
        f"<p>{html.escape(note)}</p>"
        "<form method=\"post\" action=\"/login\">"
        + _hidden("login", token)
        + "<p><label>IP address <input name=\"host\"></label></p>"
        "<p><label>Username <input name=\"username\"></label></p>"
        "<p><label>Password <input name=\"password\" "
        "type=\"password\"></label></p>"
        "<p><button type=\"submit\">Connect</button></p>"
        "</form>"
        "<p>Footage stays on this PC. This page does not play it.</p>"
    )
    return _page("MIPC local", body)


def _hidden(name: str, value: str) -> str:
    return (
        f"<input type=\"hidden\" name=\"{html.escape(name)}\" "
        f"value=\"{html.escape(value)}\">"
    )


def _form(csrf: str, action: str, label: str, fields: str = "") -> str:
    return (
        "<form method=\"post\" action=\"/control\">"
        + _hidden("csrf", csrf)
        + _hidden("action", action)
        + fields
        + f"<button type=\"submit\">{html.escape(label)}</button></form>"
    )


def _level(csrf: str, action: str, label: str, value: str) -> str:
    field = (
        f"<label>{html.escape(label)} "
        f"<input name=\"level\" type=\"number\" min=\"0\" max=\"100\" "
        f"value=\"{html.escape(value)}\">%</label> "
    )
    return _form(csrf, action, "Set", field)


def _pick(
    csrf: str,
    action: str,
    label: str,
    current: str,
    choices: tuple[str, ...],
) -> str:
    buttons = []
    for choice in choices:
        mark = " *" if choice == current else ""
        buttons.append(
            _form(csrf, action, choice + mark, _hidden("value", choice))
        )
    return f"<p>{html.escape(label)}</p>" + "".join(buttons)


def app_page(state: dict[str, str], csrf: str) -> bytes:
    status = html.escape(state.get("status", ""))
    picture = (
        "<img src=\"/live\" alt=\"Live picture\">"
        f"<p id=\"status\">{status}</p>"
        "<script>setInterval(function(){var el="
        "document.getElementById('status');fetch('/state').then(function(r)"
        "{if(r.status===401){throw new Error('out')}return r.json()})"
        ".then(function(d){if(el)el.textContent=d.status||'';})"
        ".catch(function(e){if(el)el.textContent=e.message==='out'?"
        "'Signed out: reload the page to sign in again':"
        "'The viewer did not answer'})},2000)</script>"
    )
    watch = "Stop watch" if state.get("watch") == "1" else "Watch"
    watch_value = "0" if state.get("watch") == "1" else "1"
    controls = [
        picture,
        _form(csrf, "snapshot", "Snapshot"),
        _form(csrf, "save", "Save"),
        _form(csrf, "watch", watch, _hidden("value", watch_value)),
        _pick(
            csrf,
            "picture",
            state.get("picture_help", ""),
            state.get("picture", ""),
            ("Main 1280x720", "Smaller"),
        ),
        _form(csrf, "nudge", "Up left", _hidden("value", "up-left")),
        _form(csrf, "nudge", "Up", _hidden("value", "up")),
        _form(csrf, "nudge", "Up right", _hidden("value", "up-right")),
        _form(csrf, "nudge", "Left", _hidden("value", "left")),
        _form(csrf, "nudge", "Right", _hidden("value", "right")),
        _form(csrf, "nudge", "Down left", _hidden("value", "down-left")),
        _form(csrf, "nudge", "Down", _hidden("value", "down")),
        _form(csrf, "nudge", "Down right", _hidden("value", "down-right")),
        "<p>Positions stored in the window:</p>",
        *(
            _form(csrf, "position", f"Go {slot}", _hidden("value", str(slot)))
            for slot in range(1, POSITION_SLOTS + 1)
        ),
        "<h2>Change password</h2>",
        _form(
            csrf,
            "password",
            "Set password",
            "<label>Current password <input name=\"current\" "
            "type=\"password\"></label> "
            "<label>New password <input name=\"new\" "
            "type=\"password\"></label> "
            "<label>Confirm <input name=\"confirm\" "
            "type=\"password\"></label> ",
        ),
        "<h2>Hardware</h2>",
        f"<p>{html.escape(state.get('sd_help', ''))}</p>",
        _pick(
            csrf,
            "night",
            state.get("night_help", "Night vision"),
            state.get("night", "Auto"),
            ("Auto", "PC", "Off", "On"),
        ),
        _form(
            csrf,
            "flip",
            "Flip picture",
            _hidden("value", "0" if state.get("flip") == "1" else "1"),
        ),
        _pick(
            csrf,
            "flicker",
            state.get("flicker_help", ""),
            state.get("flicker", "50 Hz"),
            ("50 Hz", "60 Hz"),
        ),
        _level(csrf, "mic", "Microphone", state.get("mic", "0")),
        _form(
            csrf,
            "mic_mute",
            "Mute" if state.get("mic_mute") != "1" else "Unmute",
            _hidden("value", "0" if state.get("mic_mute") == "1" else "1"),
        ),
        _level(csrf, "speaker", "Speaker", state.get("speaker", "0")),
        f"<p>{html.escape(state.get('disk', ''))}</p>",
        _form(
            csrf,
            "record",
            "Record off" if state.get("record") == "1" else "Record on",
            _hidden("value", "0" if state.get("record") == "1" else "1"),
        ),
        # Format, Repair and Unmount ask for a confirm on the PC: they
        # are in the window only (#143).
        _form(csrf, "mount", "Mount"),
        _level(csrf, "brightness", "Brightness", state.get("brightness", "0")),
        _level(csrf, "contrast", "Contrast", state.get("contrast", "0")),
        _level(csrf, "color", "Color", state.get("color", "0")),
        _level(csrf, "sharpness", "Sharpness", state.get("sharpness", "0")),
        _form(
            csrf,
            "copy",
            "Copy off" if state.get("copy") == "1" else "Copy to this PC",
            _hidden("value", "0" if state.get("copy") == "1" else "1"),
        ),
        f"<p>{html.escape(state.get('folder', ''))}</p>",
        f"<p>{html.escape(state.get('copy_help', ''))}</p>",
        _pick(
            csrf,
            "segment",
            "Increment",
            state.get("segment", "30 min"),
            ("5 min", "15 min", "30 min", "45 min", "60 min"),
        ),
        _level(csrf, "day", "Day sensitivity", state.get("day", "0")),
        _level(
            csrf,
            "night_level",
            "Night sensitivity",
            state.get("night_level", "0"),
        ),
        _form(
            csrf,
            "track",
            "Track off" if state.get("track") == "1" else "Track",
            _hidden("value", "0" if state.get("track") == "1" else "1"),
        ),
        _form(
            csrf,
            "face",
            "Face off" if state.get("face") == "1" else "Face",
            _hidden("value", "0" if state.get("face") == "1" else "1"),
        ),
        _form(
            csrf,
            "alarm",
            "Alarm off" if state.get("alarm") == "1" else "Alarm",
            _hidden("value", "0" if state.get("alarm") == "1" else "1"),
        ),
        _form(csrf, "defaults", "Defaults"),
        f"<p>{html.escape(state.get('motion_help', ''))}</p>",
        "<form method=\"post\" action=\"/logout\">"
        + _hidden("csrf", csrf)
        + "<button type=\"submit\">Sign out</button></form>",
    ]
    return _page("MIPC local", "".join(controls))


class BrowserHandler(BaseHTTPRequestHandler):
    viewer: object
    gate: Gate

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _send(
        self, code: int, body: bytes, content: str, cookie: str = ""
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def _reject_peer(self) -> bool:
        if client_ok(self.client_address[0]) and host_ok(
            self.headers.get("Host")
        ):
            return False
        self._send(403, b"Forbidden", "text/plain")
        return True

    def _token(self) -> str:
        return _cookie_token(self.headers.get("Cookie"))

    def _authed(self) -> str | None:
        return self.gate.csrf_for(self._token(), time.monotonic())

    def _read_form(self) -> dict[str, str] | None:
        length = self.headers.get("Content-Length", "0")
        if not length.isdigit() or int(length) > _BODY_LIMIT:
            self._send(413, b"Too large", "text/plain")
            return None
        return _fields(self.rfile.read(int(length)))

    def do_GET(self) -> None:
        if self._reject_peer():
            return
        path = self.path.split("?", 1)[0]
        csrf = self._authed()
        if path == "/live":
            if csrf is None:
                self._send(401, b"Sign in", "text/plain")
                return
            self._live()
            return
        if path == "/state":
            if csrf is None:
                self._send(401, b"{}", "application/json")
                return
            state = _view(self.viewer)
            body = json.dumps(
                {"status": state.get("status", "")}
            ).encode("utf-8")
            self._send(200, body, "application/json")
            return
        if path != "/":
            self._send(404, b"Not found", "text/plain")
            return
        if csrf is None:
            token, cookie = self._login_cookie()
            self._send(
                200,
                login_page(
                    "Sign in with the camera password.", token
                ),
                "text/html; charset=utf-8",
                cookie,
            )
            return
        self._send(
            200,
            app_page(_view(self.viewer), csrf),
            "text/html; charset=utf-8",
        )

    def do_POST(self) -> None:
        if self._reject_peer():
            return
        form = self._read_form()
        if form is None:
            return
        path = self.path.split("?", 1)[0]
        now = time.monotonic()
        if path == "/login":
            self._login(form, now)
            return
        if path == "/logout":
            self._logout(form, now)
            return
        if path != "/control":
            self._send(404, b"Not found", "text/plain")
            return
        token = self._token()
        if not self.gate.allow(token, form.get("csrf", ""), now):
            self._send(403, b"Forbidden", "text/plain")
            return
        action = form.get("action", "")
        try:
            _control(self.viewer, action, form)
        except Exception:
            self._send(500, b"The camera refused the request", "text/plain")
            return
        csrf = self.gate.csrf_for(token, now)
        if csrf is None:
            # A new password ends every session, this one included.
            login, cookie = self._login_cookie()
            self._send(
                200,
                login_page("Signed out. Sign in again.", login),
                "text/html; charset=utf-8",
                cookie,
            )
            return
        self._send(
            200,
            app_page(_view(self.viewer), csrf),
            "text/html; charset=utf-8",
        )

    def _login_cookie(self) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        cookie = (
            f"mipc_login={token}; HttpOnly; SameSite=Strict; Path=/"
        )
        return token, cookie

    def _login_matches(self, form: dict[str, str]) -> bool:
        saved = _cookie_token(
            self.headers.get("Cookie"), "mipc_login"
        )
        given = form.get("login", "")
        if not saved or not given:
            return False
        return hmac.compare_digest(saved, given)

    def _login(self, form: dict[str, str], now: float) -> None:
        token, cookie = self._login_cookie()
        if not self._login_matches(form):
            self._send(
                403,
                login_page(
                    "Sign in with the camera password.", token
                ),
                "text/html; charset=utf-8",
                cookie,
            )
            return
        if not self.gate.begin(now):
            self._send(
                429,
                login_page("Wait a moment, then try again.", token),
                "text/html; charset=utf-8",
                cookie,
            )
            return
        password = form.get("password", "")
        ok = False
        try:
            ok = _login(
                self.viewer,
                form.get("host", ""),
                form.get("username", ""),
                password,
            )
        except Exception:
            ok = False
        finally:
            self.gate.finish(time.monotonic(), bool(ok))
        if not ok:
            token, cookie = self._login_cookie()
            self._send(
                401,
                login_page(
                    "Not signed in. Connect in the window on the PC first, "
                    "then use the same address, user and password.",
                    token,
                ),
                "text/html; charset=utf-8",
                cookie,
            )
            return
        token, _csrf = self.gate.open(now)
        cookie = f"mipc={token}; HttpOnly; SameSite=Strict; Path=/"
        csrf = self.gate.csrf_for(token, now) or ""
        self._send(
            200,
            app_page(_view(self.viewer), csrf),
            "text/html; charset=utf-8",
            cookie,
        )

    def _logout(self, form: dict[str, str], now: float) -> None:
        token = self._token()
        if not self.gate.allow(token, form.get("csrf", ""), now):
            self._send(403, b"Forbidden", "text/plain")
            return
        self.gate.close(token)
        login, cookie = self._login_cookie()
        self._send(
            200,
            login_page("Signed out.", login),
            "text/html; charset=utf-8",
            cookie,
        )

    def _live(self) -> None:
        self.send_response(200)
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Type",
            "multipart/x-mixed-replace; boundary=frame",
        )
        self.end_headers()
        previous = b""
        token = self._token()
        try:
            while self.gate.csrf_for(token, time.monotonic()) is not None:
                frame = _jpeg(self.viewer)
                if frame and frame != previous:
                    previous = frame
                    self.wfile.write(
                        b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                    )
                    self.wfile.write(frame)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
                time.sleep(0.2)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


def _view(viewer: object) -> dict[str, str]:
    fn = getattr(viewer, "web_view")
    state = fn()
    if not isinstance(state, dict):
        return {}
    clean: dict[str, str] = {}
    for key, value in state.items():
        if key == "password":
            continue
        clean[str(key)] = str(value)
    return clean


def _login(viewer: object, host: str, username: str, password: str) -> bool:
    fn: Callable[..., bool] = getattr(viewer, "web_login")
    return bool(fn(host, username, password))


def _control(viewer: object, action: str, form: dict[str, str]) -> None:
    fn = getattr(viewer, "web_control")
    fn(action, form)


def _jpeg(viewer: object) -> bytes | None:
    fn = getattr(viewer, "web_jpeg", None)
    if fn is None:
        return None
    data = fn()
    if isinstance(data, bytes) and data:
        return data
    return None


def make_handler(viewer: object, gate: Gate) -> type[BrowserHandler]:
    class Bound(BrowserHandler):
        pass

    Bound.viewer = viewer
    Bound.gate = gate
    return Bound


def start_browser(
    viewer: object,
    host: str = "127.0.0.1",
    port: int = WEB_PORT,
) -> tuple[ThreadingHTTPServer, tuple[str, ...]]:
    server = ThreadingHTTPServer((host, port), make_handler(viewer, Gate()))
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever, name="mipc-web", daemon=True
    )
    thread.start()
    bound = int(server.server_address[1])
    return server, lan_urls(bound)
