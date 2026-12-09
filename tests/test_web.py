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


class FakeApp:
    def __init__(self, port):
        self.cfg = Config(unlock_pin="1", web_token="secret", web_port=port, web_bind=["127.0.0.1"])
        self.controller = Controller(self.cfg)
        self.camera = FakeCamera()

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
