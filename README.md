<img src="docs/logo.svg" width="72" alt="BlurIt logo">

# BlurIt

A webcam-triggered privacy screen for an unattended Windows PC that you use
remotely with **RustDesk over Tailscale**.

When you're connected with RustDesk and the webcam sees someone near the PC,
BlurIt covers every local monitor with a privacy screen and blocks the local
keyboard and mouse. Your RustDesk window keeps showing the normal desktop and
you keep full control.

- **Auto / On / Off** override from a small web page, the tray icon, or a hotkey sent through RustDesk
- **Live camera view** for you on the web page
- **Small live camera preview** on the privacy screen, so onlookers know they're on camera (only shown while the camera is actually giving a picture)
- **Six privacy screen designs**: Midnight, Clock, Do not disturb, Light, Frosted glass (a heavy live blur of the real desktop) and Blackout, picked on the web page
- **No gap when you connect**: the screen goes up the moment a session starts and only comes down once the camera has had a clear look
- **Schedule**: keep the privacy screen up during set hours, even before you connect
- **Heads-up in your RustDesk view**: a small badge (with a camera thumbnail) tells you the privacy screen is on and why. It sits under the privacy screen, so only you see it. It waits in the bottom-right corner above the taskbar (you can pick another spot), away from title bars and window buttons, shrinks to "Privacy screen on" after 8 seconds, and steps aside whenever your pointer comes near
- **Camera picker** with a picture from each camera, and **sensitivity / hold time** sliders on the page
- **Lock PC** button and **change PIN** on the page
- **Nothing is recorded.** Frames live in memory only and are never written to disk.
- **Over-the-air updates** from the web page, switched over without taking the privacy screen down
- **Backup and restore**: move your settings to another PC with a file, or go back to an earlier copy on this one
- **Log view** on the web page with search, a warnings filter and a Copy button

## How it works

| Piece | How |
|---|---|
| Presence detection | OpenCV: background-subtraction motion, plus face / upper-body (Haar) and full-body (HOG) detection. Default trigger: a person, or motion that lasts 2 s. The screen stays up 15 s after the last detection. |
| RustDesk session | An established RustDesk connection: direct IP (local port 21118, the usual Tailscale setup), a relay (port 21117), or another peer connection while RustDesk's connection manager is open. Connections to the ID server don't count, so a leftover RustDesk window after you disconnect doesn't keep the "session" alive. Auto mode only acts while a session is connected. |
| Privacy screen | A fullscreen window on each monitor marked `WDA_EXCLUDEFROMCAPTURE` (`SetWindowDisplayAffinity`), so screen capture, RustDesk included, sees straight through it. It is click-through and never takes focus, so your remote clicks and typing reach the real windows underneath. |
| Input blocking | Low-level keyboard and mouse hooks drop every event that is **not** flagged as injected. RustDesk replays your input with `SendInput`, which Windows flags as injected (`LLKHF_INJECTED` / `LLMHF_INJECTED`), so only the physical devices are blocked. |
| Mouse pointer | Hidden on the local screens while the privacy screen is up (Magnification API `MagShowSystemCursor`). RustDesk draws your pointer in the viewer itself, so you keep it. |
| Control page | Plain HTTP on the Tailscale address only (plus localhost), protected by a random token. Tailscale encrypts the traffic. |
| Heads-up badge | A small click-through window that is *not* excluded from capture, kept directly under each monitor's privacy screen in the z-order. People at the PC can't see it; RustDesk, which sees through the privacy screen, shows it on top of the desktop. |
| Frosted glass | Every 1.5 s it captures what's under the privacy screen (which capture skips), shrinks it 48 times, blurs and darkens it. Nothing readable survives; it stays in memory only. |
| Supervisor | `python -m blurit` starts a small supervisor that runs the app as a worker. It restarts the worker if it crashes, locking Windows first if a session was active, and it performs updates. |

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
3. **Session ends, PC locks.** Input is only ever blocked while a RustDesk session is connected. 30 s after the session drops (time to reconnect), BlurIt locks Windows and then takes the privacy screen down, so the PC is never left open. You can turn the lock off on the web page.
4. **Time limit.** Input blocking is released after 240 minutes of continuous blocking (`max_block_minutes`, 0 = no limit).
5. **Crash = locked, then restarted.** The hooks and windows belong to the worker process, so Windows removes them if it dies. The supervisor then locks Windows (if a session was active), makes sure the mouse pointer is visible, and starts BlurIt again.
6. **Remote control.** From the RustDesk session you can always use the web page, the tray icon or the hotkey (**Ctrl+Alt+Shift+P** toggles). While input is blocked, the hotkey only works from RustDesk, not from the local keyboard.

## Loopholes checked

| Someone at the PC tries to... | What happens |
|---|---|
| Use the keyboard, mouse or touchpad, or plug in another one | Blocked. Only injected (RustDesk) input gets through. |
| Press Ctrl+Alt+Del, then Task Manager | Task Manager opens under the privacy screen and can't be used. Lock / Sign out keep the PC private. |
| Press Win+L | Windows locks, which keeps the PC private. |
| Cover or unplug the camera | Counts as "someone is there" during a session (fail closed). The screen stays on, and the page shows "covered or unavailable". |
| Wait out of camera view | Turn on **Keep the privacy screen on once triggered**, so it stays on until you switch it off. |
| Pull the network cable, or wait for you to disconnect | After 30 s Windows locks, then the privacy screen comes down. |
| Kill or crash BlurIt | They can't reach Task Manager. If it crashes anyway, the supervisor locks Windows and restarts it. |
| Plug in another monitor | Covered within about a second. The overlay is rebuilt before the old one is removed. |
| Guess the PIN | 5 tries, then 60 s lockout, repeating. That's about 70 days of non-stop guessing on average for a 6-digit PIN. |

**Still open (Windows limits):**

- **Touchscreens and pens** send touch input that low-level mouse hooks can't see, so someone could tap things under the privacy screen. If the host has a touchscreen, disable it in Device Manager.
- **Precision touchpad gestures**, such as three-finger swipes, are handled by Windows directly and may open Task View. Test this on a laptop host.
- **Admin windows:** if an app running as administrator (for example an admin PowerShell) is focused, Windows doesn't let a normal program block keys typed into it. Close admin windows before you leave the PC.
- **Shell pop-ups:** notifications, the Start menu and UAC prompts can appear above the privacy screen. Turn on Do Not Disturb on the host.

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
The cookie remembers the token after the first visit, so later you can open
`http://<tailscale-ip>:8765/` without it. Lost the token? Through RustDesk, use
the tray icon's **Open control page**, run `.\.venv\Scripts\python -m blurit --show-access`
in the BlurIt folder, or copy `web_token` from `%APPDATA%\BlurIt\config.json`.

The page has a sidebar with **Overview** (camera and status), **Privacy screen**
(design and preview), **Schedule**, **Camera & detection**, **Settings**,
**Backup**, **Updates** and **Log**. The Auto/On/Off switch, the privacy status and a
**Lock PC** button stay at the top of every section.

- **Schedule**: rows of days plus start and end times. During those hours Auto
  keeps the privacy screen up even before you connect (and, if you leave the
  option on, blocks the local keyboard and mouse; the PIN still unlocks). If
  someone at the PC switches it off with the PIN, your next RustDesk session
  starts protected again.
- **Cover the screen the moment I connect** (on by default): a new session
  starts covered, and the screen only comes down once the camera has had a
  clear, usable view for 3 seconds.
- **Camera & detection**: what triggers the screen (a person, a person or
  lasting motion, or any motion), motion sensitivity, how long motion must last
  and how long the screen stays up. **Find cameras** tries each camera and
  shows a picture from each. On Windows, **Automatic** first tries the webcam's native format with the default camera settings. If you set a custom capture size or frame rate, Automatic requests those values. If the preview is still black, try **Windows capture mode → Media Foundation (camera defaults)**, run **Find cameras** again, and select the matching preview.
- **Change PIN** next to the unlock PIN on the Overview.

- **Auto**: privacy screen while you're connected *and* someone is detected.
- **On**: privacy screen now (input is blocked only while a RustDesk session is connected).
- **Off**: no privacy screen.
- Camera view: live frames from memory. The camera only runs during a RustDesk session, in **On** mode, or while you're watching it on the page.
- **Settings** on the page: show or hide the camera preview on the privacy screen, hide the mouse pointer, lock Windows when RustDesk disconnects, and keep the privacy screen on once triggered.
- **Privacy screen design** on the page: Midnight (default), Clock, Do not disturb, Light or Blackout. It switches right away, even while the screen is up.
- Without a working camera (none plugged in, or one that only sends a blank picture), the privacy screen leaves out the preview and the "monitored by camera" line.
- **Privacy screen message**: change the line under the title on the Privacy screen page.
- **Motion meter** on Camera & detection: live movement against the point where it starts to count, so you can set the sensitivity by eye.
- **Log**: the recent log, including what happened while you were disconnected. Use **Copy log** to grab it.

### Backup and restore

On the **Backup** page:

- **Download settings** saves your settings, schedule and design to a file. **Choose a file** on another PC shows what would change before you accept. Camera settings stay behind unless you ask for them. The file never holds the access token, and holds the unlock PIN only if you tick the box (it is readable text, so keep that file safe). A copied `config.json` works too.
- **Copies on this PC** are in `%APPDATA%\BlurIt\backups`. BlurIt makes one before the first change of the day, before an update or rollback, and before a restore, import or reset. It keeps your 20 newest and its own 12 newest. These copies include the PIN, like `config.json` itself.
- **Reset settings** goes back to the defaults but keeps your PIN, access token and camera choice.

A restore never changes the access token, the network settings or where updates come from.

If `config.json` gets damaged (or a hand edit has a typo), BlurIt starts from its last good copy, `config.json.bak`, says so on the page, and keeps the unreadable file as `config.broken.json`.

### Updates

The **Software** card checks the `main` branch of the GitHub repo every 6 hours,
or when you click **Check for updates**. **Install update**:

1. downloads that exact commit into `%LOCALAPPDATA%\BlurIt\versions\`
2. installs any changed requirements and self-tests the new code
3. starts the new version next to the running one. It takes over the privacy screen and input blocking in the same state, then the old one exits, so there's no gap
4. after 20 healthy seconds the new version becomes current. If it fails before that, BlurIt goes back to the previous version by itself. **Roll back** does the same by hand.

Updates need BlurIt to be started with `python -m blurit`, which runs the supervisor. The installed logon task does this.

## Settings

`%APPDATA%\BlurIt\config.json` is created on first run. See
[`config.example.json`](config.example.json). The toggles on the web page
save to it directly. For other keys, edit the file and restart the BlurIt task.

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
| `fail_closed` | `true` | covered/unplugged camera counts as someone present during a session |
| `lock_on_session_end` | `true` | lock Windows after the session has been gone for the grace period |
| `latch` | `false` | keep the screen on once triggered until switched off |
| `hide_cursor` | `true` | hide the mouse pointer on the local screens while covered |
| `show_camera_preview` | `true` | small live camera preview on the privacy screen (only while the camera works) |
| `overlay_theme` | `midnight` | privacy screen design: `midnight`, `clock`, `notice`, `light`, `frosted` or `blackout` |
| `heads_up` | `true` | badge in your RustDesk view while the privacy screen is on |
| `heads_up_position` | `bottom-right` | where the badge sits: `bottom-right`, `bottom-center`, `bottom-left` (all above the taskbar) or `top-center` |
| `start_covered` | `true` | cover the screen from the start of a session until the camera looks clear |
| `start_clear_seconds` | `3` | how long the camera must look clear at the start of a session |
| `schedule_enabled` | `false` | use the schedule |
| `schedule` | Mon–Fri 08:00–18:00 | list of `{"days": [0..6], "start": "HH:MM", "end": "HH:MM"}`, Monday = 0 |
| `schedule_blocks_input` | `true` | also block local input during scheduled hours |
| `overlay_message` | `This computer is being used remotely.` | text under the title |
| `update_branch` | `main` | branch that updates come from |
| `camera_index` | `0` | which webcam |
| `web_bind` | `["tailscale"]` | `tailscale` = Tailscale IPs + localhost, or a list of addresses |
| `web_port` | `8765` | control page port |

## Known limits

- `WDA_EXCLUDEFROMCAPTURE` needs Windows 10 2004+. On older Windows the overlay would show up in your RustDesk view too (the web page warns you).
- Detection is local and simple (no cloud, no AI service). Tune `trigger` and `motion_min_area_fraction` if it fires on lights or pets.
- Requires OpenCV 4.x. OpenCV 5 dropped the face and body detectors (BlurIt falls back to motion only).

## Development

```bash
pip install -r requirements-dev.txt
pytest
python -m blurit --no-supervisor --simulate-session   # app only, pretend RustDesk is connected
```

The decision logic (`controller.py`), PIN handling, detection, session
detection, supervisor, updater and web server are unit tested on any OS. The overlay and input hooks are Windows-only and
need testing on a real machine. See the checklist below.

### First-run test checklist (on the host)

1. Start BlurIt, connect from the other PC with RustDesk, open the control page.
2. Set **On**: local monitors show the privacy screen with the camera preview. Your RustDesk view still shows the desktop.
3. Move the local mouse and type on the local keyboard: nothing happens. Move and type through RustDesk: it works.
4. Type the PIN + Enter on the local keyboard: the screen turns off.
5. Set **Auto**, walk in front of the camera: the screen comes on within about a second, and goes off 15 s after you leave.
6. Cover the camera with your hand during a session (in **Auto**): after about 3 s the screen comes on and the page says "covered or unavailable".
7. With the privacy screen on, the local mouse pointer is hidden, but you still see and use your pointer in RustDesk.
8. Turn the camera preview off on the web page: it disappears from the privacy screen. Pick another design: the screen changes right away.
9. Disconnect RustDesk: about 30 s later Windows locks and the privacy screen comes down. Reconnect, sign in, and check the log on the page.
10. Connect with nobody in front of the camera: the screen is up from the first second and comes down about 3 s after the camera starts.
11. With the privacy screen on, look at your RustDesk window: a "Privacy screen on" badge shows in the bottom-right corner, above the taskbar. Move your pointer onto it: it gets out of the way. Look at the PC's monitors: no badge.
12. Turn on the schedule for the current hour: the screen goes up without a session. Type the PIN at the PC: it comes down.
