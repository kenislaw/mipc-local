# mipc-local

Local Windows viewer for one MIPC or Kamtron camera that already has an address on your own network.

The window talks only to that address. It does not use an MIPC account. An address is accepted only when it is in `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, loopback, or link-local. A hostname is accepted only when every IPv4 answer is in those ranges. The session then uses that IPv4 address, so a later DNS change cannot move it. HTTP redirects are refused, and the process proxy settings are not used.

## What you can do

- Sign in to the camera's own HTTP API with the username and password for that camera.
- Take a JPEG snapshot and save it.
- Repeat the snapshot while Watch is on.
- Nudge pan and tilt, on a camera that has those motors.
- Turn the mouse wheel over the picture to zoom in on this PC, up to 4x, centered on the point under the cursor. The status line shows the zoom while Watch runs. Right-click shows the whole picture again. The camera picture, snapshots and copies are not changed.
- Tick Motion alert to hear a beep on this PC when the live picture changes enough to draw the motion box, at most once in 30 seconds. The time shows in the title and the status line, and on the browser page. A light switched on or night vision switching also counts. Nothing is sent to the camera or anywhere else.
- Tick Edit zones to mark parts of the picture that motion ignores, for example a window, a TV or a curtain that moves. Drag over the picture to mark a 32 by 18 grid. A drag that starts on a mark clears marks, and Delete clears them all. Marked zones count for nothing: no sampled motion, no motion box and no alert. While Watch runs, the status line says how many zones are ignored. The zones belong to the picture, not the room: after a pan or a move to a stored position, mark them again. The zones stay in the settings file on this PC. The camera's own motion mask is not changed.
- Tick Picture only, or double-click the picture, to hide the control panels so the picture fills the window. The choice is kept for the next start. F11 toggles full screen. Esc leaves both.
- Move with the arrow keys or the arrow buttons when no text field has focus. The Step box between the arrows sets how far one press moves: 5, 10, 20, 40 or 80 steps. This camera keeps no position of its own, so the viewer counts the steps it sends from a corner it can find: turned far enough left and down, the motors stop there. After Connect, choose Find the corner under Store once, then aim and pick Store this view as position 1 to 4. The positions are kept on this PC. Go turns to the corner first, then out by the stored steps, so a move the camera made by itself does not carry over. Each step waits until the picture settles, so a Go takes several seconds. Calibrate, also under Store, takes a few minutes with Watch on: from the corner it turns up to the top stop, back to mid tilt, then right to the far stop, where a turn shows in the picture. It keeps the camera's range, so later corners take fewer steps, then goes to the middle. Every move is written to moves.log beside the settings file. Calibrate also measures how far each step moves the picture. Store keeps a 96 by 54 gray picture of the view in the positions folder beside the settings. After a Go the viewer compares the live view with it and makes up to three correcting moves, each at most half a step and each closer than the last; the status line says when the view matches. Go home, under Store, turns to the middle of that range. Restart camera, also under Store, restarts it: the camera turns through its range as it starts, and then Find the corner is needed again before Store. Untick Track under Hardware, or the camera may follow motion away from a stored view. Patrol goes to each stored position in turn and stays 20 seconds after it arrives. A move by hand ends Patrol. While Watch runs, a message stays in the status line for 8 seconds before the Watch line returns.
- Open Settings to see the model and firmware, set the camera clock from this PC, choose the date, time and label drawn on the picture, rename the camera, or restart it. The clock matters because a camera with no internet route cannot set its own. A part the camera refuses shows the camera's reason and the other parts still work. Save camera details writes the camera's answers to read calls to a JSON file, without the serial, addresses, network names or passwords, so the next controls can be built from this camera's real values.

### Keys and mouse on the picture

| Do | To |
|:--|:--|
| Arrow keys | Pan and tilt the camera, when no text field has focus |
| Click the picture | Give it the keys, so the arrows pan |
| Mouse wheel | Zoom in or out on this PC, up to 4x |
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

The checks use a fake camera. They do not join Wi-Fi and they do not contact the vendor.

## Current limit

The window reaches a camera only at a private LAN address, and only with that
camera's own username and password. The camera this project was started for is
on a private network in `192.168.0.0/16`. After the owner restored factory
settings, Connect opens a session.

How changes are reviewed is in `AGENTS.md`.
