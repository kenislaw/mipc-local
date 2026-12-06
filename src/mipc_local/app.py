"""Local window for one MIPC camera. No vendor account and no cloud address."""

import io
import re
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk

from mipc_local.config import config_path, load_config, save_config
from mipc_local.session import Session

# A failed frame waits this long, then Watch tries again.
# A good frame does not wait. The camera, not this gap, sets the pace.
WATCH_RETRY_S = 0.4


def _status_text(exc: BaseException) -> str:
    text = str(exc).replace("\n", " ")
    text = re.sub(r"https?://\S+", "[camera]", text)
    return text[:300]


def watch_wait(failed: bool) -> float:
    if failed:
        return WATCH_RETRY_S
    return 0.0


class Viewer:
    def __init__(self, root, session_factory=Session, config_file=None):
        self.root = root
        self.session_factory = session_factory
        self.config_file = config_file or config_path()
        self.session = None
        self._photo = None
        self._jpeg = None
        self._watch_thread = None
        self._watch_gen = 0
        self._watch_stop = threading.Event()
        self._camera = threading.Lock()
        self._frame_at = 0.0
        root.title("MIPC local")
        root.minsize(880, 640)
        stored = {"host": "", "username": ""}
        try:
            stored = load_config(self.config_file)
        except (OSError, ValueError):
            stored = {"host": "", "username": ""}
        self.host = tk.StringVar(value=stored["host"])
        self.username = tk.StringVar(value=stored["username"])
        self.password = tk.StringVar()
        self.new_password = tk.StringVar()
        self.confirm_password = tk.StringVar()
        self.watch = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value="Enter the camera LAN address")
        self._build()

    def _build(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        controls = ttk.Frame(self.root, padding=(12, 12, 12, 0))
        controls.grid(row=0, column=0, sticky="ew")
        controls.columnconfigure(0, weight=1, uniform="pane")
        controls.columnconfigure(1, weight=1, uniform="pane")
        camera = ttk.LabelFrame(controls, text="Camera", padding=8)
        camera.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        camera.columnconfigure(1, weight=1)
        camera.rowconfigure(3, weight=1)
        self._field(camera, 0, "IP address", self.host, False)
        self._field(camera, 1, "Username", self.username, False)
        self._field(camera, 2, "Password", self.password, True)
        ttk.Button(camera, text="Connect", command=self.connect).grid(
            row=3, column=1, sticky="sew", pady=(8, 0)
        )
        picture = ttk.LabelFrame(controls, text="Picture", padding=8)
        picture.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        for column in range(3):
            picture.columnconfigure(column, weight=1, uniform="act")
        ttk.Button(picture, text="Snapshot", command=self.snapshot).grid(
            row=0, column=0, sticky="ew", padx=(0, 4)
        )
        ttk.Button(picture, text="Save", command=self.save).grid(
            row=0, column=1, sticky="ew", padx=4
        )
        ttk.Checkbutton(
            picture,
            text="Watch",
            variable=self.watch,
            command=self._toggle_watch,
        ).grid(row=0, column=2, sticky="ew", padx=(4, 0))
        pad = ttk.Frame(picture)
        pad.grid(row=1, column=0, columnspan=3, pady=(8, 0))
        self._move(pad, 0, 1, "Up", 0, 20)
        self._move(pad, 1, 0, "Left", -20, 0)
        self._move(pad, 1, 2, "Right", 20, 0)
        self._move(pad, 2, 1, "Down", 0, -20)
        for column in range(3):
            pad.columnconfigure(column, minsize=88, uniform="move")
        self.stage = ttk.Frame(self.root, padding=12)
        self.stage.grid(row=1, column=0, sticky="nsew")
        self.image = ttk.Label(self.stage, anchor="center")
        self.image.pack(fill="both", expand=True)
        bottom = ttk.Frame(self.root, padding=(12, 0, 12, 0))
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.columnconfigure(0, weight=1, uniform="pane")
        bottom.columnconfigure(1, weight=1, uniform="pane")
        secret = ttk.LabelFrame(bottom, text="Change password", padding=8)
        secret.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        secret.columnconfigure(1, weight=1)
        self._field(secret, 0, "New password", self.new_password, True)
        self._field(secret, 1, "Confirm", self.confirm_password, True)
        ttk.Button(
            secret, text="Set password", command=self.change_password
        ).grid(row=2, column=1, sticky="ew", pady=(8, 0))
        ttk.Label(
            self.root, textvariable=self.status, padding=(12, 8)
        ).grid(row=3, column=0, sticky="ew")

    def _field(
        self,
        form: tk.Widget,
        row: int,
        label: str,
        variable: tk.StringVar,
        secret: bool,
    ) -> None:
        ttk.Label(form, text=label, width=14, anchor="w").grid(
            row=row, column=0, sticky="w", padx=(0, 8), pady=2
        )
        ttk.Entry(
            form, textvariable=variable, show="*" if secret else ""
        ).grid(row=row, column=1, sticky="ew", pady=2)

    def _move(
        self,
        pad: tk.Widget,
        row: int,
        col: int,
        text: str,
        tilt_x: int,
        tilt_y: int,
    ) -> None:
        ttk.Button(
            pad,
            text=text,
            width=8,
            command=lambda x=tilt_x, y=tilt_y: self.nudge(x, y),
        ).grid(row=row, column=col, padx=2, pady=2, sticky="ew")

    def connect(self) -> None:
        self._stop_watch()
        self.watch.set(False)
        try:
            session = self.session_factory(
                self.host.get(), self.username.get(), self.password.get()
            )
            session.connect()
        except Exception as exc:
            self.session = None
            self.status.set(_status_text(exc))
            return
        self.session = session
        self._remember()
        self.status.set("Connected")

    def change_password(self) -> None:
        if self.session is None:
            self.status.set("Connect first")
            return
        new = self.new_password.get()
        if new != self.confirm_password.get():
            self.status.set("New password does not match")
            return
        try:
            with self._camera:
                self.session.set_password(self.password.get(), new)
        except Exception as exc:
            self.status.set(_status_text(exc))
            return
        self.password.set(new)
        self.new_password.set("")
        self.confirm_password.set("")
        self.status.set("Password set")

    def snapshot(self) -> None:
        if self.session is None:
            self.status.set("Connect first")
            return
        try:
            with self._camera:
                data = self.session.snapshot()
        except Exception as exc:
            self.status.set(_status_text(exc))
            return
        self._show(data)
        self.status.set(f"Snapshot {len(data)} bytes")

    def save(self):
        if not self._jpeg:
            self.status.set("Take a snapshot first")
            return
        path = filedialog.asksaveasfilename(
            parent=self.root,
            defaultextension=".jpg",
            filetypes=[("JPEG", "*.jpg")],
        )
        if not path:
            return
        from pathlib import Path

        Path(path).write_bytes(self._jpeg)
        self.status.set(f"Saved {path}")

    def nudge(self, tilt_x, tilt_y):
        if self.session is None:
            self.status.set("Connect first")
            return
        try:
            with self._camera:
                self.session.nudge(tilt_x, tilt_y)
        except Exception as exc:
            self.status.set(_status_text(exc))
            return
        self.status.set("Moved")

    def _show(self, data: bytes) -> None:
        from PIL import Image, ImageTk

        image = Image.open(io.BytesIO(data))
        width = self.stage.winfo_width()
        height = self.stage.winfo_height()
        if width < 100 or height < 100:
            width, height = 960, 540
        image.thumbnail((width, height))
        self._photo = ImageTk.PhotoImage(image)
        self._jpeg = data
        self.image.configure(image=self._photo)

    def _remember(self):
        try:
            save_config(self.config_file, self.host.get().strip(), self.username.get().strip())
        except OSError as exc:
            self.status.set(_status_text(exc))

    def _toggle_watch(self) -> None:
        if self.watch.get():
            if self.session is None:
                self.watch.set(False)
                self.status.set("Connect first")
                return
            self._start_watch()
            return
        self._stop_watch()

    def _start_watch(self) -> None:
        self._stop_watch()
        self._watch_stop.clear()
        self._watch_gen += 1
        gen = self._watch_gen
        self._frame_at = 0.0
        thread = threading.Thread(
            target=self._watch_loop,
            args=(gen,),
            name="mipc-watch",
            daemon=True,
        )
        self._watch_thread = thread
        thread.start()

    def _watch_loop(self, gen: int) -> None:
        while gen == self._watch_gen:
            failed = False
            try:
                with self._camera:
                    if gen != self._watch_gen or self.session is None:
                        return
                    data = self.session.snapshot()
            except Exception as exc:
                failed = True
                self.root.after(
                    0, lambda e=exc, g=gen: self._watch_error(e, g)
                )
            else:
                self.root.after(
                    0, lambda d=data, g=gen: self._watch_frame(d, g)
                )
            if self._watch_stop.wait(watch_wait(failed)):
                return

    def _watch_error(self, exc: BaseException, gen: int) -> None:
        if gen != self._watch_gen:
            return
        self.status.set(_status_text(exc))

    def _watch_frame(self, data: bytes, gen: int) -> None:
        if gen != self._watch_gen:
            return
        self._show(data)
        now = time.perf_counter()
        if self._frame_at:
            gap = max(now - self._frame_at, 0.001)
            self.status.set(f"Watching {1 / gap:.1f} fps")
        else:
            self.status.set("Watching")
        self._frame_at = now

    def _stop_watch(self) -> None:
        self._watch_gen += 1
        self._watch_stop.set()
        self._watch_thread = None


def main():
    root = tk.Tk()
    Viewer(root)
    root.mainloop()
