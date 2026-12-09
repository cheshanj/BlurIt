import json
import subprocess
import sys

import pytest

from blurit import supervisor


@pytest.fixture
def sup(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    calls = []
    monkeypatch.setattr(supervisor, "lock_workstation", lambda: calls.append("lock"))
    monkeypatch.setattr(supervisor, "force_show_cursor", lambda: calls.append("cursor"))
    s = supervisor.Supervisor([])
    spawned = []

    def fake_spawn(code_dir, takeover=None, seconds=30):
        p = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])
        s.workers[p.pid] = (p, code_dir)
        s.ids[p.pid] = {p.pid}
        spawned.append((p.pid, code_dir, takeover))
        return p.pid
    monkeypatch.setattr(s, "spawn", fake_spawn)
    yield s, calls, spawned, tmp_path
    for p, _ in s.workers.values():
        p.kill()


def wait_exit(p):
    p.kill()
    p.wait()


def test_crash_while_armed_locks_and_restarts(sup):
    s, calls, spawned, _ = sup
    pid = s.spawn(supervisor.CODE_DIR)
    (s.run / f"armed-{pid}").write_text("1")
    wait_exit(s.workers[pid][0])
    s.step()
    assert calls == ["lock", "cursor"]
    assert len(spawned) == 2 and not (s.run / f"armed-{pid}").exists()


def test_clean_exit_unarmed_restarts_without_lock(sup):
    s, calls, spawned, _ = sup
    pid = s.spawn(supervisor.CODE_DIR)
    p = s.workers[pid][0]
    p.terminate()
    p.wait()
    s.step()
    assert "lock" not in calls and len(spawned) == 2


def test_handoff_and_healthy_updates_pointer(sup, tmp_path):
    s, calls, spawned, _ = sup
    old = s.spawn(supervisor.CODE_DIR)
    new_dir = tmp_path / "v2"
    (new_dir / "blurit").mkdir(parents=True)
    (new_dir / "blurit" / "__main__.py").write_text("")
    (s.run / "update.json").write_text(json.dumps({"path": str(new_dir), "old_pid": old}))
    s.step()
    new_pid, d, takeover = spawned[-1]
    assert d == new_dir and takeover == old
    # old exits cleanly after handing over: no lock, no restart
    wait_exit(s.workers[old][0])
    s.step()
    assert "lock" not in calls and len(spawned) == 2
    (s.run / f"healthy-{new_pid}").write_text("1")
    s.step()
    ptr = supervisor.read_pointer()
    assert ptr["path"] == str(new_dir) and ptr["previous"] == str(supervisor.CODE_DIR)
    assert supervisor.current_code_dir() == new_dir


def test_quit_flag_stops_restarts(sup):
    s, calls, spawned, _ = sup
    pid = s.spawn(supervisor.CODE_DIR)
    (s.run / "quit").write_text("1")
    wait_exit(s.workers[pid][0])
    s.step()
    assert s.quit and len(spawned) == 1


def test_flags_written_by_launcher_child_are_matched(sup):
    """A venv python.exe launcher starts the real worker as a child process."""
    s, calls, spawned, tmp_path = sup
    pid = s.spawn(supervisor.CODE_DIR)
    child = 999999
    s.ids[pid].add(child)                      # what _track_children finds
    (s.run / f"armed-{child}").write_text("1")
    wait_exit(s.workers[pid][0])
    s.step()
    assert calls[:1] == ["lock"]
    assert not (s.run / f"armed-{child}").exists()


def test_healthy_from_child_pid_updates_pointer(sup, tmp_path):
    s, calls, spawned, _ = sup
    new_dir = tmp_path / "v3"
    (new_dir / "blurit").mkdir(parents=True)
    (new_dir / "blurit" / "__main__.py").write_text("")
    pid = s.spawn(new_dir)
    s.ids[pid].add(424242)
    (s.run / "healthy-424242").write_text("1")
    s.step()
    assert supervisor.current_code_dir() == new_dir


def test_track_children_finds_real_children(sup):
    s, calls, spawned, _ = sup
    p = subprocess.Popen([sys.executable, "-c",
                          "import subprocess,sys,time; c=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); time.sleep(30)"])
    s.workers[p.pid] = (p, supervisor.CODE_DIR)
    s.ids[p.pid] = {p.pid}
    import time
    for _ in range(50):
        s._track_children()
        if len(s.ids[p.pid]) > 1:
            break
        time.sleep(0.1)
    assert len(s.ids[p.pid]) == 2
    import psutil
    for c in psutil.Process(p.pid).children(recursive=True):
        c.kill()
