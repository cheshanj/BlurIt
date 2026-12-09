# BlurIt

A webcam-triggered privacy screen for an unattended Windows PC that you use
remotely with **RustDesk over Tailscale**.

When you're connected with RustDesk and the webcam sees someone near the PC,
BlurIt covers every local monitor with a privacy screen and blocks the local
keyboard and mouse. Your RustDesk window keeps showing the normal desktop and
you keep full control.

- **Auto / On / Off** override from a small web page, the tray icon, or a hotkey sent through RustDesk
- **Live camera view** for you on the web page
- **Small live camera preview** on the privacy screen, so onlookers know they're on camera
- **Nothing is recorded.** Frames live in memory only and are never written to disk.

## How it works

| Piece | How |
|---|---|
| Presence detection | OpenCV: background-subtraction motion, plus face / upper-body (Haar) and full-body (HOG) detection. Default trigger: a person, or motion that lasts 2 s. The screen stays up 15 s after the last detection. |
| RustDesk session | Watches for RustDesk's connection-manager process (`rustdesk.exe --cm`) or an established connection on the direct-IP port 21118. Auto mode only acts while a session is connected. |
| Privacy screen | A fullscreen window on each monitor marked `WDA_EXCLUDEFROMCAPTURE` (`SetWindowDisplayAffinity`), so screen capture, RustDesk included, sees straight through it. It is click-through and never takes focus, so your remote clicks and typing reach the real windows underneath. |
| Input blocking | Low-level keyboard and mouse hooks drop every event that is **not** flagged as injected. RustDesk replays your input with `SendInput`, which Windows flags as injected (`LLKHF_INJECTED` / `LLMHF_INJECTED`), so only the physical devices are blocked. |
| Control page | Plain HTTP on the Tailscale address only (plus localhost), protected by a random token. Tailscale encrypts the traffic. |

### Why not RustDesk's built-in privacy mode?

RustDesk's privacy mode is switched on from the **viewer** side, so the host
can't turn it on automatically when the camera sees someone. Its overlay mode
can be dismissed locally with **Ctrl+P**, and its virtual-display mode turns
the local monitors off, which isn't the goal here. BlurIt uses the same
overlay technique without a local escape key. You can still use RustDesk's
privacy mode by hand alongside BlurIt.

## Failsafes (you can't lock yourself out)

1. **Your PIN.** At the PC, type the 6-digit unlock PIN and press Enter. The privacy screen turns off. Five wrong tries lock PIN entry for 60 s.
2. **Ctrl+Alt+Del** always works because no program can block it. From there, Lock or Sign out are safe ways out. Task Manager would open under the privacy screen with input still blocked.
3. **Session ends, everything ends.** Input is only ever blocked while a RustDesk session is connected. 30 s after the session drops, BlurIt goes back to Auto, which takes the screen down.
4. **Time limit.** Input blocking is released after 240 minutes of continuous blocking (`max_block_minutes`, 0 = no limit).
5. **Crash = released.** The hooks and windows belong to the BlurIt process. If it exits or crashes, Windows removes them immediately.
6. **Remote control.** From the RustDesk session you can always use the web page, the tray icon or the hotkey (**Ctrl+Alt+Shift+P** toggles). While input is blocked, the hotkey only works from RustDesk, not from the local keyboard.

## Install (on the unattended PC)

Requirements: Windows 10 version 2004 or newer (Windows 11 is fine), Python 3.10+, a webcam, RustDesk and Tailscale.

If Python isn't installed, get the 64-bit Windows installer from
[python.org](https://www.python.org/downloads/windows/) and tick **Add
python.exe to PATH**. (On managed PCs `winget` is often broken.)

### Quick test without installing

In a normal (not admin) PowerShell window, in the BlurIt folder:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m blurit --show-access   # control page link + unlock PIN
.\.venv\Scripts\python -m blurit                 # runs with the log in this window
```

### Install to start at logon

In a **normal** PowerShell window (not "Run as administrator", and not a
separate admin account), so everything is saved under your own user:

```powershell
cd <the BlurIt folder>
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

No admin rights are needed. The installer creates `.venv`, installs the
requirements, and registers a **BlurIt** task that starts at your logon as
your user. Settings and the log live in `%APPDATA%\BlurIt`. At the end it
prints:

```
Control page: http://100.x.y.z:8765/?token=...
Unlock PIN:   123456
```

Save both. To see them again, run `.\.venv\Scripts\python -m blurit --show-access` in the BlurIt folder.
Uninstall with `scripts\uninstall.ps1`.

## Use

From your other computer (on the same tailnet), open the control page link.
The cookie remembers the token after the first visit.

- **Auto**: privacy screen while you're connected *and* someone is detected.
- **On**: privacy screen now (input is blocked only while a RustDesk session is connected).
- **Off**: no privacy screen.
- Camera view: live MJPEG from memory. The camera only runs during a RustDesk session, in **On** mode, or while the page is open.

## Settings

`%APPDATA%\BlurIt\config.json` is created on first run. See
[`config.example.json`](config.example.json). Restart the BlurIt task after editing.

| Key | Default | Meaning |
|---|---|---|
| `trigger` | `person_or_motion` | `person`, `motion`, or `person_or_motion` (person, or motion lasting `motion_sustain_seconds`) |
| `motion_min_area_fraction` | `0.02` | share of the picture that must change to count as motion |
| `hold_seconds` | `15` | keep the screen up this long after the last detection |
| `require_rustdesk_session` | `true` | Auto only acts during a RustDesk session |
| `session_end_grace_seconds` | `30` | wait before resetting after a session drops (covers reconnects) |
| `unlock_pin` | random | digits only |
| `hotkey` | `ctrl+alt+shift+p` | toggle hotkey sent through RustDesk |
| `max_block_minutes` | `240` | release input after this long (0 = never) |
| `camera_index` | `0` | which webcam |
| `web_bind` | `["tailscale"]` | `tailscale` = Tailscale IPs + localhost, or a list of addresses |
| `web_port` | `8765` | control page port |

## Known limits

- Windows draws a few things above any normal topmost window: the Start menu, some taskbar flyouts, the notification centre, UAC prompts and the lock screen. If you open the Start menu from RustDesk while the privacy screen is up, people in the room can see it briefly. RustDesk's own overlay mode has the same limit.
- `WDA_EXCLUDEFROMCAPTURE` needs Windows 10 2004+. On older Windows the overlay would show up in your RustDesk view too (the web page warns you).
- Detection is local and simple (no cloud, no AI service). Tune `trigger` and `motion_min_area_fraction` if it fires on lights or pets.
- When BlurIt runs as a standard (non-admin) user, Windows doesn't let it block input that goes to elevated windows, such as an app running as administrator. Those windows are still covered by the privacy screen.
- Requires OpenCV 4.x. OpenCV 5 dropped the face and body detectors (BlurIt falls back to motion only).

## Development

```bash
pip install -r requirements-dev.txt
pytest
python -m blurit --simulate-session   # pretend a RustDesk session is connected
```

The decision logic (`controller.py`), PIN handling, detection and web server
are unit tested on any OS. The overlay and input hooks are Windows-only and
need testing on a real machine. See the checklist below.

### First-run test checklist (on the host)

1. Start BlurIt, connect from the other PC with RustDesk, open the control page.
2. Set **On**: local monitors show the privacy screen with the camera preview. Your RustDesk view still shows the desktop.
3. Move the local mouse and type on the local keyboard: nothing happens. Move and type through RustDesk: it works.
4. Type the PIN + Enter on the local keyboard: the screen turns off.
5. Set **Auto**, walk in front of the camera: the screen comes on within about a second, and goes off 15 s after you leave.
6. Disconnect RustDesk: within about 30 s everything is back to normal.
