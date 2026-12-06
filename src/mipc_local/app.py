"""Local window for one MIPC camera. No vendor account and no cloud address."""

import io
import re
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk

from mipc_local.config import config_path, load_config, save_config
from mipc_local.session import REQUEST_TIMEOUT, Session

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
        root.minsize(720, 520)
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

    def _build(self):
        form = ttk.Frame(self.root, padding=8)
        form.pack(fill="x")
        self._row(form, 0, "Camera IP", self.host, secret=False)
        self._row(form, 1, "Username", self.username, secret=False)
        self._row(form, 2, "Password", self.password, secret=True)
        self._row(form, 3, "New password", self.new_password, secret=True)
        self._row(form, 4, "Confirm", self.confirm_password, secret=True)
        buttons = ttk.Frame(form)
        buttons.grid(row=5, column=1, sticky="w", pady=6)
        ttk.Button(buttons, text="Connect", command=self.connect).pack(side="left")
        ttk.Button(buttons, text="Snapshot", command=self.snapshot).pack(side="left", padx=6)
        ttk.Button(buttons, text="Save", command=self.save).pack(side="left")
        ttk.Button(
            buttons, text="Set password", command=self.change_password
        ).pack(side="left", padx=6)
        ttk.Checkbutton(buttons, text="Watch", variable=self.watch, command=self._toggle_watch).pack(
            side="left", padx=12
        )
        pad = ttk.Frame(form)
        pad.grid(row=6, column=1, sticky="w", pady=4)
        ttk.Button(pad, text="Left", command=lambda: self.nudge(-20, 0)).pack(side="left")
        ttk.Button(pad, text="Up", command=lambda: self.nudge(0, 20)).pack(side="left", padx=4)
        ttk.Button(pad, text="Down", command=lambda: self.nudge(0, -20)).pack(side="left")
        ttk.Button(pad, text="Right", command=lambda: self.nudge(20, 0)).pack(side="left", padx=4)
        self.stage = ttk.Frame(self.root)
        self.stage.pack(fill="both", expand=True, padx=8, pady=4)
        self.image = ttk.Label(self.stage)
        self.image.pack(fill="both", expand=True)
        ttk.Label(self.root, textvariable=self.status, padding=8).pack(fill="x")

    def _row(self, form, row, label, variable, secret):
        ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=2)
        ttk.Entry(form, textvariable=variable, width=42, show="*" if secret else "").grid(
            row=row, column=1, sticky="we"
        )
        form.columnconfigure(1, weight=1)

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
        thread = self._watch_thread
        self._watch_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=REQUEST_TIMEOUT + 1)


def main():
    root = tk.Tk()
    Viewer(root)
    root.mainloop()
