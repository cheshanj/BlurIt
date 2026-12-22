"""Supervisor: the long-lived process that keeps a BlurIt worker running.

``python -m blurit`` starts this. It launches the worker (the real app) from
the current code version and:

* restarts the worker if it crashes. If the worker died while "armed"
  (a RustDesk session was connected or the privacy screen was up), it first
  locks Windows and makes sure the mouse pointer is visible again, so a
  crash never leaves the PC open;
* performs seamless updates: when a worker asks for a handoff, it starts the
  new version next to the old one; the old one exits once the new one has
  taken over;
* makes a new version "current" only after it has run healthily, so a bad
  update rolls back to the previous version by itself.

Worker <-> supervisor talk through small files in %LOCALAPPDATA%\\BlurIt\\run.
Stdlib + psutil only, so it stays tiny and stable.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

from .updater import CODE_DIR, pointer_path, read_pointer
from .winutil import force_show_cursor, lock_workstation, run_dir

log = logging.getLogger("blurit.supervisor")

MAX_RESTARTS = 5          # within RESTART_WINDOW seconds
RESTART_WINDOW = 600


def valid_code_dir(p) -> bool:
    return bool(p) and Path(p).joinpath("blurit", "__main__.py").exists()


def current_code_dir() -> Path:
    p = read_pointer().get("path")
    return Path(p) if valid_code_dir(p) else CODE_DIR


def write_pointer(path: Path, previous: Path | None) -> None:
    data = {"path": str(path), "previous": str(previous) if previous else None,
            "since": time.strftime("%Y-%m-%dT%H:%M:%S")}
    tmp = pointer_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, pointer_path())


class Supervisor:
    def __init__(self, extra_args: list[str]):
        self.extra = extra_args
        self.run = run_dir()
        self.workers: dict[int, tuple[subprocess.Popen, Path]] = {}
        # process ids that belong to each worker: the one we started plus its
        # children (a venv's python.exe launcher starts the real Python as a child)
        self.ids: dict[int, set[int]] = {}
        self.restarts: deque[float] = deque()
        self.quit = False

    def spawn(self, code_dir: Path, takeover: int | None = None) -> int:
        args = [sys.executable, "-m", "blurit", "--worker", *self.extra]
        if takeover:
            args += ["--takeover", str(takeover)]
        env = dict(os.environ, BLURIT_SUPERVISED="1")
        env.pop("PYTHONPATH", None)
        p = subprocess.Popen(args, cwd=str(code_dir), env=env)
        os.environ.pop("BLURIT_CONFIG_NOTICE", None)     # only the first worker needs to say it
        self.workers[p.pid] = (p, code_dir)
        self.ids[p.pid] = {p.pid}
        log.info("started worker %s from %s%s", p.pid, code_dir,
                 f" (taking over from {takeover})" if takeover else "")
        return p.pid

    def _track_children(self) -> None:
        try:
            import psutil
        except ImportError:
            return
        for pid, (p, _d) in self.workers.items():
            if p.poll() is None:
                try:
                    self.ids.setdefault(pid, {pid}).update(
                        c.pid for c in psutil.Process(pid).children(recursive=True))
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass

    def _owner(self, some_pid: int) -> int | None:
        for pid, ids in self.ids.items():
            if some_pid in ids:
                return pid
        return None

    def _cleanup_files(self, pid: int) -> None:
        for i in self.ids.pop(pid, {pid}):
            for name in (f"armed-{i}", f"handoff-{i}.json", f"ready-for-{i}", f"healthy-{i}"):
                try:
                    (self.run / name).unlink()
                except FileNotFoundError:
                    pass

    def step(self) -> None:
        self._track_children()
        # 1. handoff requests from a worker
        req = self.run / "update.json"
        if req.exists():
            try:
                data = json.loads(req.read_text(encoding="utf-8"))
                req.unlink()
                if valid_code_dir(data.get("path")):
                    self.spawn(Path(data["path"]), takeover=int(data["old_pid"]))
                else:
                    log.error("handoff to invalid folder %s", data.get("path"))
            except (OSError, ValueError, KeyError):
                log.exception("bad handoff request")

        # 2. a worker that has run healthily becomes the current version
        for f in self.run.glob("healthy-*"):
            try:
                pid = int(f.name.split("-", 1)[1])
            except ValueError:
                continue
            f.unlink(missing_ok=True)
            owner = self._owner(pid)
            if owner in self.workers:
                new_dir = self.workers[owner][1]
                cur = current_code_dir()
                if new_dir.resolve() != cur.resolve():
                    write_pointer(new_dir, cur)
                    log.info("version %s is now current (previous: %s)", new_dir, cur)

        # 3. workers that exited
        for pid, (p, _dir) in list(self.workers.items()):
            code = p.poll()
            if code is None:
                continue
            del self.workers[pid]
            armed = any((self.run / f"armed-{i}").exists() for i in self.ids.get(pid, {pid}))
            others = any(w.poll() is None for w, _ in self.workers.values())
            if (self.run / "quit").exists():
                self.quit = True
            log.info("worker %s exited with %s (armed=%s, others running=%s)", pid, code, armed, others)
            if not others and (armed or code != 0):
                if armed:
                    lock_workstation()
                force_show_cursor()
            self._cleanup_files(pid)

        # 4. keep one worker running
        if not self.workers and not self.quit:
            now = time.monotonic()
            while self.restarts and now - self.restarts[0] > RESTART_WINDOW:
                self.restarts.popleft()
            if len(self.restarts) >= MAX_RESTARTS:
                log.error("worker keeps failing; waiting a minute before retrying")
                time.sleep(60)
                self.restarts.clear()
            self.restarts.append(now)
            self.spawn(current_code_dir())

    def loop(self) -> int:
        (self.run / "quit").unlink(missing_ok=True)
        self.spawn(current_code_dir())
        try:
            while not (self.quit and not self.workers):
                self.step()
                time.sleep(0.5)
        except KeyboardInterrupt:
            log.info("stopping")
            for p, _ in self.workers.values():
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.terminate()
        (self.run / "quit").unlink(missing_ok=True)
        return 0


def single_instance() -> bool:
    if sys.platform != "win32":
        return True
    import ctypes
    k = ctypes.windll.kernel32
    k.CreateMutexW(None, False, "Local\\BlurItSupervisor")
    return k.GetLastError() != 183


def main(extra_args: list[str]) -> int:
    # If a newer version is current, run that version's supervisor instead
    # (we just wait for it, so Task Scheduler still sees one running task).
    cur = current_code_dir()
    if cur.resolve() != CODE_DIR.resolve() and not os.environ.get("BLURIT_REDIRECTED"):
        log.info("running supervisor from current version %s", cur)
        env = dict(os.environ, BLURIT_REDIRECTED="1")
        return subprocess.call([sys.executable, "-m", "blurit", *extra_args], cwd=str(cur), env=env)
    if not single_instance():
        log.error("BlurIt supervisor is already running")
        return 1
    return Supervisor(extra_args).loop()
