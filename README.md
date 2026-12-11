# mipc-local

Local Windows viewer for one MIPC or Kamtron camera that already has an address on your own network.

The window talks only to that address. It does not use an MIPC account. An address is accepted only when it is in `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, loopback, or link-local. A hostname is accepted only when every IPv4 answer is in those ranges. The session then uses that IPv4 address, so a later DNS change cannot move it. HTTP redirects are refused, and the process proxy settings are not used.

## What you can do

- Sign in to the camera's own HTTP API with the username and password for that camera.
- Take a JPEG snapshot and save it.
- Repeat the snapshot while Watch is on.
- Nudge pan and tilt, on a camera that has those motors.
- Turn the mouse wheel over the picture to zoom in on this PC, up to 4x, centered on the point under the cursor. The status line shows the zoom while Watch runs. Hold the left button and drag to move the zoomed picture; with Edit zones ticked, the left button paints zones instead. Right-click shows the whole picture again. The camera picture, snapshots and copies are not changed.
- Tick Motion alert to hear a beep on this PC when the live picture changes enough to draw the motion box, at most once in 30 seconds. The time shows in the title and the status line, and on the browser page. Motion is a change of brightness over at least three 16-pixel cells, spanning two cells each way: the camera's clock, sensor noise and a brightness change of the whole picture up to about a third do not count. A light switched on, night vision switching or a moving reflection still counts; mark a zone to leave a reflection out. Nothing is sent to the camera or anywhere else.
- Night vision: Auto is the camera's own light sensor, which on this camera turns night vision on in a lit room. PC decides from the picture instead. To fit it to your room, press Set dark level with Watch on when the room is as dark as it gets before you want night vision: the camera turns to colour for a few seconds, the room is measured, and PC then turns night vision on at that light or darker, and off again when a look finds it a little lighter. The levels are kept. A room brighter than 100 is refused, since that is a lit room. When PC is chosen, and after each Connect, the camera turns to colour for a few seconds and night vision goes on if the room looks dark. In colour, night vision goes on when the picture stays dark for 30 seconds. In night vision, every 10 minutes it turns off for a few seconds to look at the room, staying off when the room is light. PC needs Watch on and this viewer open: it decides from the live picture, and when the viewer closes the camera keeps the last mode. It waits while a move runs, and the motion alert is quiet for a few seconds after a switch it made. The choice is kept for the next start. Night vision runs at about 15 fps against 25 in colour. Frame rate first asks the camera to keep the frame rate up in low light rather than lower the noise; it needs a connected camera, is sent only once you tick or untick it, and is kept only when the camera takes it. The status line says whether the camera kept it, and Connect sends it again when the camera does not report it. If the camera does not report it, compare the fps in the status line. Each switch is written to moves.log with the picture's brightness.
- Tick Edit zones to mark parts of the picture that motion ignores, for example a window, a TV or a curtain that moves. Drag over the picture to mark a 32 by 18 grid. A drag that starts on a mark clears marks, and Delete clears them all. Marked zones count for nothing: no sampled motion, no motion box and no alert. While Watch runs, the status line says how many zones are ignored. The zones belong to the picture, not the room: after a pan or a move to a stored position, mark them again. The zones stay in the settings file on this PC. The camera's own motion mask is not changed.
- Tick Picture only, or double-click the picture, to hide the control panels so the picture fills the window. The choice is kept for the next start. F11 toggles full screen. Esc leaves both.
- Move with the arrow keys or the arrow buttons when no text field has focus; the corner buttons (Up-left and the rest), Home, Page Up, End and Page Down, and the number pad move both ways at once. Hold a move button down, or a key, to keep moving. Once Measure range has learned the motor speed, the viewer keeps about a quarter second of turning queued, so the camera turns without stopping, and stops about a quarter second after you let go, however long you held. A held move goes out in short pieces, which turn slower than one long move: the viewer times them at 0.87 of the learned speed (on the owner's camera 61 to 63 steps a second, against 74 for a long move). Until the motor speed is learned, a Step goes out every 80 ms. The middle of the pad shows where the camera points: pan from the left stop and tilt up from the bottom stop, in steps, following a turn while it runs, and the picture's zoom in this window. The upright Step slider beside the arrows sets how far one press moves, from 5 steps at the bottom to 80 at the top, in fives; it is kept for the next start, and the arrow keys move the camera again as soon as you let go of it. Rest the pointer on any button or checkbox to see what it does, what it needs first, and whether it changes the camera or only this PC. A move button moves on press, not release. The camera's own picture shows a press about half a second later; the viewer moves the picture it has at once by the shift the press will give, leaving the window's background where the new view will come in, and takes the shift back as the camera's picture shows the turn. The camera answers a few presses seconds late and turns them only then; the moved picture waits for such a press rather than sliding back and coming forward again. Where the picture is moved ahead, the strip the new view comes in by is drawn from the room the camera showed at rest during this session, each frame kept at the place its picture shows; where the camera has not looked yet, the picture's own edge is stretched over it, so the window's background never shows there. The camera's frames while its picture turns are blurred, so they are skipped: the window keeps the last still picture where it is, and the next still one lands in the same place. While a button or key is held at the motor's speed, each frame is shown as it comes instead: a kept picture would slide on with a growing empty edge. A held corner button or key (Up-left and the rest) moves the picture ahead only until the camera's picture shows the turn, then shows the camera's frames as they come: the camera turns the two axes of a held corner move unevenly (on the owner's camera about half the tilt sent, and for a moment none), so a picture moved ahead ran on and then slid back. In a dark view the camera's frames often match nowhere: a held button then moves the picture ahead by no more than the motor turned in about the last 0.3 s, and a held corner button stops moving it ahead once the frames show the camera turning. Frames reach the PC unevenly, though the camera takes them evenly, so the window shows each one a frame interval after the last, never more than one interval late; while a press leads the picture, each is shown as it comes. It needs the picture scale from Measure range. The gears have play: a press that turns an axis back the other way first turns 0 to 5 steps without moving the view, so such a press, or a Go's correction, adds 2 steps of pan or 3 of tilt. Once the picture stands still after hand presses, moves.log says how far they turned (hands turned=) against how far they were asked to; that needs Watch on and the picture scale from Measure range. A press turns 0.8 to 1.3 times its steps, so when a pan is a whole step or more off, the position count takes the pan the picture showed (moves.log: count follows the pan); not at a stop, and not the tilt yet. This camera keeps no position of its own, so the viewer counts the steps it sends. Beside Store are four buttons. Find corner turns down and left in one move longer than the whole range: the motor runs out the rest of it against the mechanical stops, as the camera does when it starts, and there the count is 0, 0; then it raises the view. It needs no picture. Calibrate does the same and then goes to the middle of the pan range. Measure range, at the bottom of the Store list, finds each stop in the picture (Watch on, a few minutes) and learns the pan range, how far a step moves the picture and how fast the motors turn; Calibrate keeps those. Its sweep alone would read the pan speed low, because a sweep step lasts about as long as the picture holds a change. Its move to the middle, like Calibrate's, goes in one piece and times the turn stop to stop in the picture, from the first frame that shows it turning to the last, and sets the pan speed from it; flat Go moves of 100 steps or more refine it, by the median of the last seven from three on, never above 70 steps a second. It is kept, so the move into the corner and Go wait no longer than the camera turns (moves.log: turned= and pan speed). A long move still waits for the picture's lag of about half a second. The ball camera has no top stop to rely on, so tilt is counted up from the bottom. Home goes to the middle of the pan range at the height of the highest stored position. Restart restarts the camera, which turns through its range as it starts. The camera runs every move for its whole length, even against a stop, and queues the next one. It turns both axes along one straight line, at about 30 steps a second along a steep line and 62 to 69 along a flat one, so the viewer times each move that way and sends nothing more until the camera is free; Measure range approaches each stop in small steps. Store opens a list of positions 1 to 4; a position is the counted steps from the corner, kept on this PC with a 96 by 54 gray picture of the view in the positions folder beside the settings. Go turns straight there from where the camera points, then makes up to three corrections until the view matches the stored picture; after a restart or when the aim is not known it finds the corner first. While the camera moves, a small window over the viewer shows each step and has a Stop button; the rest of the window waits. The camera has no stop command, so a long move goes to it in pieces of about 0.3 s of turning, each sent before the last one ends; Stop, or an arrow press, sends no more of them, and the camera stops within about half a second. Untick Track under Hardware, or the camera may follow motion away from a stored view. Patrol goes to each stored position in turn and stays 20 seconds after it arrives. Every move is written to moves.log beside the settings file. Every action says in the status line whether it worked, failed or was stopped; a message other than the Watch line stays 8 seconds, and a move's progress stays until the move ends.
- Open Settings to see the model and firmware, set the camera clock from this PC, choose the date, time and label drawn on the picture, rename the camera, or restart it. The clock matters because a camera with no internet route cannot set its own. A part the camera refuses shows the camera's reason and the other parts still work. Save camera details writes the camera's answers to read calls to a JSON file, without the serial, addresses, network names or passwords, so the next controls can be built from this camera's real values.

### Keys and mouse on the picture

| Do | To |
|:--|:--|
| Arrow keys | Pan and tilt the camera, when no text field has focus |
| Home, Page Up, End, Page Down | Diagonal moves: up-left, up-right, down-left, down-right |
| Number pad | 8 2 4 6 straight, 7 9 1 3 diagonal, with Num Lock on or off |
| Click the picture | Give it the keys, so the arrows pan |
| Mouse wheel | Zoom in or out on this PC, up to 4x |
| Left-drag, zoomed in | Move the zoomed picture |
| Right-click | Show the whole picture again |
| Double-click | Picture only on or off, except while Edit zones is ticked |
| Drag, with Edit zones ticked | Mark or clear the zones motion ignores |
| Delete, with Edit zones ticked | Clear all zones |
| F11 | Full screen on or off |
| Esc | Leave full screen and Picture only |

The picture fits the window, also on a screen larger than the camera's 1280x720.

[docs/hardware-map.md](docs/hardware-map.md) lists every camera part in the protocol, where the viewer shows it, and why some are left out.

The camera protocol comes from the BSD-3-Clause package [mipc-camera-client](https://github.com/pan-maruda/mipc-camera-client-python) 0.1.3. This repository does not copy that package. Login uses `http://<camera>/ccm/` on the address you typed.

## What this does not do

- It does not put the camera on Wi-Fi. A factory-reset camera of this family waits for a sound or QR payload that carries the 2.4 GHz name and passphrase. This program does not send that payload.
- It does not view the camera through the vendor cloud.
- It does not stop the camera firmware from opening its own outbound connections. A different viewer cannot remove that. To keep pictures off the vendor network, give the camera no route to the internet.
- It does not play the RTMP URL. If you ask the library for one later, this code still rejects a URL whose host is not a LAN address.

## Privacy

- The password stays in the window. The config file stores the camera address and username only, under `%APPDATA%\mipc-local\config.json`.
- There is no telemetry and no account signup.
- Requests use an 8 second timeout.
- A snapshot must be a JPEG and must be 8 MB or smaller.

The factory password is printed on the camera. It is often widely known for this product line. Change it in the camera after local login works. Do not commit the password or the camera serial.

## Run

Python 3.10 or newer. Tk must be available. Run these commands from the repository directory, with `python` on `PATH`.

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\python.exe -m mipc_local
```

Start the window with the last command.

Enter the camera's LAN address, then the local username and password. Connect, then Snapshot.

The window also serves a browser page at `http://127.0.0.1:8780`. It signs in only to the session the window already has, with the same address, username and password. It never connects to a camera itself. By default only this PC can open it. Tick "Browser page for other devices" to let a phone on the same network open it. The page is plain HTTP, so the password crosses that network unencrypted. Reconnecting or changing the password signs every browser out.

## Checks

```
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The same tests in parallel processes, in about half the time:

```
.venv\Scripts\python.exe tools\run_tests.py
```

The checks use a fake camera. They do not join Wi-Fi and they do not contact the vendor.

## Current limit

The window reaches a camera only at a private LAN address, and only with that
camera's own username and password. The camera this project was started for is
on a private network in `192.168.0.0/16`. After the owner restored factory
settings, Connect opens a session.

How changes are reviewed is in `AGENTS.md`.
