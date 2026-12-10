"""Over-the-air updates from GitHub, applied without taking the privacy screen down.

Flow ("A/B" like a car update):
  1. check   - ask GitHub for the newest commit on the update branch
  2. stage   - download that exact commit as a zip into
               %LOCALAPPDATA%\\BlurIt\\versions\\<sha>, install any changed
               requirements, and self-test the new code
  3. handoff - the running copy asks the supervisor to start the new copy.
               The new copy puts up its own overlay and input blocking in
               the same state, then the old copy exits. No gap.
  4. confirm - after the new copy has run for a while the supervisor makes it
               the "current" version. If it dies before that, the supervisor
               restarts the previous version (automatic rollback).
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from .winutil import local_dir

log = logging.getLogger(__name__)

CODE_DIR = Path(__file__).resolve().parent.parent
KEEP_VERSIONS = 3


def versions_dir() -> Path:
    p = local_dir() / "versions"
    p.mkdir(parents=True, exist_ok=True)
    return p


def pointer_path() -> Path:
    return local_dir() / "current.json"


def read_pointer() -> dict:
    try:
        return json.loads(pointer_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def build_info(code_dir: Path = CODE_DIR) -> dict:
    try:
        return json.loads((code_dir / "BUILD.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"sha": None, "message": "manual install", "date": None}


def _http_json(url: str, timeout: float = 15) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "BlurIt-updater"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _http_bytes(url: str, timeout: float = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "BlurIt-updater"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def parse_version(text: str) -> tuple[int, ...] | None:
    m = re.search(r'__version__\s*=\s*["\']([0-9][0-9.]*)["\']', text or "")
    return tuple(int(x) for x in m.group(1).split(".") if x) if m else None


def local_version() -> tuple[int, ...]:
    from . import __version__
    return parse_version(f'__version__ = "{__version__}"') or (0,)


def safe_extract(data: bytes, target: Path) -> None:
    """Extract a GitHub zip (one top-level folder) into target, refusing path tricks."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if n and not n.endswith("/")]
        tops = {n.split("/", 1)[0] for n in z.namelist()}
        if len(tops) != 1:
            raise ValueError("unexpected archive layout")
        target.mkdir(parents=True, exist_ok=True)
        root = target.resolve()
        for name in names:
            rel = name.split("/", 1)[1] if "/" in name else ""
            if not rel:
                continue
            dest = (target / rel).resolve()
            if root != dest and root not in dest.parents:
                raise ValueError(f"unsafe path in archive: {name}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(name) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)


def console_python() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        return str(exe.with_name("python.exe"))
    return str(exe)


def _no_window() -> int:
    return 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW


class Updater:
    def __init__(self, cfg, begin_handoff):
        """begin_handoff(path) asks the app to hand over to the code in path."""
        self.cfg = cfg
        self.begin_handoff = begin_handoff
        self.current = build_info()
        self.latest: dict | None = None
        self.state = "idle"
        self.detail = ""
        self.checked_at: float | None = None
        self._busy = threading.Lock()

    # ---- status ------------------------------------------------------------
    def status(self) -> dict:
        cur = self.current.get("sha")
        latest = (self.latest or {}).get("sha")
        prev = read_pointer().get("previous")
        return {
            "current": {"sha": cur, "short": cur[:7] if cur else None,
                        "message": self.current.get("message"), "date": self.current.get("date")},
            "latest": self.latest,
            "available": bool(latest and latest != cur and (self.latest or {}).get("installable")),
            "state": self.state,
            "detail": self.detail,
            "checked_at": self.checked_at,
            "branch": self.cfg.update_branch,
            "can_rollback": bool(prev and Path(prev).joinpath("blurit", "__main__.py").exists()),
        }

    def _set(self, state: str, detail: str = "") -> None:
        self.state, self.detail = state, detail
        log.info("update: %s %s", state, detail)

    # ---- check ---------------------------------------------------------------
    def check(self) -> dict:
        repo, branch = self.cfg.update_repo, self.cfg.update_branch
        try:
            data = _http_json(f"https://api.github.com/repos/{repo}/commits/{branch}")
            c = data["commit"]
            sha = data["sha"]
            latest = {"sha": sha, "short": sha[:7],
                      "message": c["message"].splitlines()[0][:200],
                      "date": c["committer"]["date"], "version": None, "installable": False,
                      "why": ""}
            try:
                f = _http_json(f"https://api.github.com/repos/{repo}/contents/blurit/__init__.py?ref={sha}")
                ver = parse_version(base64.b64decode(f.get("content", "")).decode("utf-8", "replace"))
            except Exception:
                ver = None
            if ver is None:
                latest["why"] = f"{branch} doesn't contain BlurIt yet"
            elif ver < local_version():
                latest["why"] = "older than the running version"
            else:
                latest["installable"] = True
            if ver:
                latest["version"] = ".".join(map(str, ver))
            self.latest = latest
            self.checked_at = time.time()
            if not self._busy.locked():
                st = self.status()
                self._set("update available" if st["available"] else
                          "up to date" if not latest["why"] else "no update", latest["why"])
        except Exception as e:  # network, rate limit, branch missing...
            self._set("check failed", str(e))
        return self.status()

    def start_periodic_checks(self) -> None:
        def loop():
            time.sleep(30)
            while True:
                self.check()
                time.sleep(max(0.5, self.cfg.update_check_hours) * 3600)
        threading.Thread(target=loop, name="update-check", daemon=True).start()

    # ---- install -------------------------------------------------------------
    def install_async(self) -> bool:
        if not self._busy.acquire(blocking=False):
            return False
        threading.Thread(target=self._install, name="update-install", daemon=True).start()
        return True

    def rollback_async(self) -> bool:
        prev = read_pointer().get("previous")
        if not prev or not Path(prev).joinpath("blurit", "__main__.py").exists():
            return False
        if not self._busy.acquire(blocking=False):
            return False

        def go():
            try:
                self._set("handing over", f"rolling back to {Path(prev).name}")
                self.begin_handoff(Path(prev))
            except Exception as e:
                log.exception("rollback failed")
                self._set("failed", str(e)[:400])
            finally:
                self._busy.release()
        threading.Thread(target=go, name="update-rollback", daemon=True).start()
        return True

    def _install(self) -> None:
        staged = None
        try:
            if not self.latest:
                self.check()
            if not self.latest or not self.status()["available"]:
                self._set("up to date")
                return
            latest = self.latest.copy()
            sha = latest["sha"]
            target = versions_dir() / sha[:12]
            if build_info(target).get("sha") != sha or not (target / "blurit" / "__main__.py").is_file():
                self._set("downloading", sha[:7])
                data = _http_bytes(f"https://api.github.com/repos/{self.cfg.update_repo}/zipball/{sha}")
                # The supervisor activates a directory by path after self-test.
                # A private directory can stay in place even when Windows holds a handle.
                staged = Path(tempfile.mkdtemp(prefix=sha[:12] + "-", dir=versions_dir()))
                target = staged
                safe_extract(data, target)
                if not (target / "blurit" / "__main__.py").is_file():
                    raise ValueError("download doesn't contain BlurIt")
                (target / "BUILD.json").write_text(json.dumps({**latest, "branch": self.cfg.update_branch}),
                                                   encoding="utf-8")

            new_req = (target / "requirements.txt").read_text(encoding="utf-8")
            try:
                old_req = (CODE_DIR / "requirements.txt").read_text(encoding="utf-8")
            except OSError:
                old_req = ""
            if new_req != old_req:
                self._set("installing requirements")
                r = subprocess.run([console_python(), "-m", "pip", "install", "-q", "-r",
                                    str(target / "requirements.txt")],
                                   capture_output=True, text=True, timeout=900,
                                   creationflags=_no_window())
                if r.returncode != 0:
                    raise RuntimeError("pip failed: " + (r.stderr or r.stdout)[-400:])

            self._set("testing new version")
            r = subprocess.run([console_python(), "-m", "blurit", "--self-test"], cwd=target,
                               capture_output=True, text=True, timeout=120,
                               creationflags=_no_window())
            if r.returncode != 0:
                raise RuntimeError("self-test failed: " + (r.stderr or r.stdout)[-400:])

            self._set("handing over", sha[:7])
            staged = None  # handoff may start a worker even if its acknowledgment times out
            self.begin_handoff(target)
            self.prune(keep={target, CODE_DIR})
        except Exception as e:
            log.exception("update failed")
            self._set("failed", str(e)[:400])
        finally:
            if staged is not None:
                shutil.rmtree(staged, ignore_errors=True)
            self._busy.release()

    def prune(self, keep: set[Path]) -> None:
        ptr = read_pointer()
        keep = {p.resolve() for p in keep}
        for k in ("path", "previous"):
            if ptr.get(k):
                keep.add(Path(ptr[k]).resolve())
        dirs = sorted((d for d in versions_dir().iterdir() if d.is_dir()),
                      key=lambda d: d.stat().st_mtime, reverse=True)
        for d in dirs[KEEP_VERSIONS:]:
            if d.resolve() not in keep:
                shutil.rmtree(d, ignore_errors=True)
