import json
import socket
import time
import urllib.request

from blurit.config import Config
from blurit.controller import Controller
from blurit.web import WebServer


class FakeCamera:
    def latest_jpeg(self):
        return 1, b"\xff\xd8fakejpeg\xff\xd9"

    def scan_jpeg(self, i):
        return b"\xff\xd8cam\xff\xd9" if i == 1 else None

    def start_scan(self):
        self.scanned = True


class FakeApp:
    def __init__(self, port, config_path=None):
        self.config_path = config_path
        self.cfg = Config(unlock_pin="1", web_token="secret", web_port=port, web_bind=["127.0.0.1"])
        self.controller = Controller(self.cfg)
        self.camera = FakeCamera()

    locked = 0
    pins = []

    def lock_now(self, source):
        self.locked += 1

    def change_pin(self, pin):
        if pin is not None and not str(pin).isdigit():
            raise ValueError("the PIN must be 4 to 12 digits")
        self.pins.append(pin)
        return pin or "000000"

    def change_settings(self, body):
        if "bad" in body:
            raise ValueError("can't set bad")

    def status(self):
        st = self.controller.state()
        return {"mode": st.mode, "screen_on": st.screen_on}


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def req(url, data=None, headers=None):
    r = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def test_web_auth_and_mode():
    port = free_port()
    app = FakeApp(port)
    srv = WebServer(app)
    srv.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        if srv.urls:
            break
        time.sleep(0.05)
    try:
        assert req(base + "/api/status")[0] == 401
        assert req(base + "/api/status?token=wrong")[0] == 401
        code, body, hdrs = req(base + "/?token=secret")
        assert code == 200 and b"BlurIt" in body
        assert "blurit=secret" in hdrs["Set-Cookie"]
        code, body, _ = req(base + "/api/status", headers={"Cookie": "blurit=secret"})
        assert code == 200 and json.loads(body)["mode"] == "auto"
        code, body, _ = req(base + "/api/mode", data=b'{"mode":"on"}',
                            headers={"X-BlurIt-Token": "secret", "Content-Type": "application/json"})
        assert code == 200 and json.loads(body)["screen_on"] is True
        assert req(base + "/api/mode", data=b'{"mode":"bogus"}',
                   headers={"X-BlurIt-Token": "secret"})[0] == 400
        code, body, _ = req(base + "/snapshot.jpg?token=secret")
        assert code == 200 and body.startswith(b"\xff\xd8")
    finally:
        srv.stop()


def test_pin_endpoint_requires_token():
    port = free_port()
    app = FakeApp(port)
    srv = WebServer(app)
    srv.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        if srv.urls:
            break
        time.sleep(0.05)
    try:
        assert req(base + "/api/pin")[0] == 401
        code, body, _ = req(base + "/api/pin", headers={"Cookie": "blurit=secret"})
        assert code == 200 and json.loads(body)["pin"] == "1"
    finally:
        srv.stop()



def test_logo_served_without_token_and_help_page():
    port = free_port()
    srv = WebServer(FakeApp(port))
    srv.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        if srv.urls:
            break
        time.sleep(0.05)
    try:
        code, body, hdrs = req(base + "/logo.svg")
        assert code == 200 and hdrs["Content-Type"] == "image/svg+xml" and b"<svg" in body
        code, body, _ = req(base + "/")
        assert code == 401 and b"--show-access" in body and b"config.json" in body
    finally:
        srv.stop()



def test_lock_pin_cameras_and_bad_settings():
    port = free_port()
    app = FakeApp(port)
    srv = WebServer(app)
    srv.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        if srv.urls:
            break
        time.sleep(0.05)
    h = {"X-BlurIt-Token": "secret", "Content-Type": "application/json"}
    try:
        assert req(base + "/api/lock", data=b"{}")[0] == 401
        assert req(base + "/api/lock", data=b"{}", headers=h)[0] == 200 and app.locked == 1
        code, body, _ = req(base + "/api/pin", data=b'{"pin":"9876"}', headers=h)
        assert code == 200 and json.loads(body)["pin"] == "9876"
        assert req(base + "/api/pin", data=b'{"pin":"abcd"}', headers=h)[0] == 400
        code, body, _ = req(base + "/api/pin", data=b'{"random":true}', headers=h)
        assert code == 200 and app.pins[-1] is None
        assert req(base + "/api/settings", data=b'{"bad":1}', headers=h)[0] == 400
        assert req(base + "/api/cameras/scan", data=b"{}", headers=h)[0] == 200 and app.camera.scanned
        code, body, _ = req(base + "/api/cameras/1.jpg?token=secret")
        assert code == 200 and body.startswith(b"\xff\xd8")
        assert req(base + "/api/cameras/3.jpg?token=secret")[0] == 404
        assert req(base + "/api/cameras/1.jpg")[0] == 401
    finally:
        srv.stop()


def test_backup_endpoints(tmp_path):
    import gzip
    import http.client
    port = free_port()
    app = FakeApp(port, tmp_path / "config.json")
    app.export_settings = lambda pin: {"kind": "blurit-settings", "pin": pin}
    app.restored = []
    app.preview_restore = lambda data, machine: {"changes": [], "machine": machine}
    app.restore_settings = lambda data, machine, pin: app.restored.append((data["settings"], machine, pin))
    srv = WebServer(app)
    srv.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        if srv.urls:
            break
        time.sleep(0.05)
    h = {"X-BlurIt-Token": "secret", "Content-Type": "application/json"}
    good = {"kind": "blurit-settings", "format": 1, "settings": {"latch": True}}
    try:
        for path in ("/api/backups", "/api/backup/export"):
            assert req(base + path)[0] == 401
        assert req(base + "/api/backup/reset", data=b"{}")[0] == 401
        code, body, hdrs = req(base + "/api/backup/export", headers=h)
        assert code == 200 and "attachment" in hdrs["Content-Disposition"] and json.loads(body)["pin"] is False
        assert json.loads(req(base + "/api/backups", headers=h)[1]) == {"backups": []}
        body = json.dumps({"data": good, "machine": True}).encode()
        assert json.loads(req(base + "/api/backup/preview", data=body, headers=h)[1])["machine"] is True
        assert not app.restored
        assert req(base + "/api/backup/restore", data=body, headers=h)[0] == 200
        assert app.restored == [({"latch": True}, True, False)]
        for bad in ({"data": {"a": 1}}, {"name": "../config.json"}, {"name": 5}, {}):
            assert req(base + "/api/backup/restore", data=json.dumps(bad).encode(), headers=h)[0] == 400
        assert req(base + "/api/settings", data=b"[1]", headers=h)[0] == 400
        assert req(base + "/api/backup/nope", data=b"{}", headers=h)[0] == 404

        # one connection serves many requests; an oversized one is refused and closed
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        for _ in range(3):
            c.request("GET", "/", headers={**h, "Accept-Encoding": "gzip"})
            r = c.getresponse()
            assert b"BlurIt" in gzip.decompress(r.read()) and not r.will_close
        c.putrequest("POST", "/api/backup/restore")
        c.putheader("X-BlurIt-Token", "secret")
        c.putheader("Content-Length", "9999999")
        c.endheaders()
        r = c.getresponse()
        assert r.status == 413 and r.will_close
    finally:
        srv.stop()
