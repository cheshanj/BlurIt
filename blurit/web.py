"""Small control page served over Tailscale.

* Listens only on this computer's Tailscale address(es) and localhost by
  default, so it is not reachable from the local network or the internet.
* Every request needs the access token from the config file (open
  ``http://<tailscale-ip>:8765/?token=...`` once; a cookie remembers it).
* The camera view is single JPEG frames served straight from memory (the
  page fetches the next one when the last has loaded). Nothing is saved.
"""

from __future__ import annotations

import gzip
import hmac
import ipaddress
import json
import logging
import os
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import psutil

from . import backup, logo

log = logging.getLogger(__name__)

TS_V4 = ipaddress.ip_network("100.64.0.0/10")
TS_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
MAX_BODY = 64 * 1024
PAGE = (Path(__file__).parent / "static" / "index.html")

NEED_TOKEN = b"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>BlurIt</title>
<link rel="icon" href="logo.svg" type="image/svg+xml">
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0e14;color:#e6edf3;
font:15px/1.5 "Segoe UI",system-ui,sans-serif}main{max-width:520px;padding:32px}img{width:56px;height:56px}
h1{font-size:22px;margin:14px 0 6px}p,li{color:#9aa4b2}code{background:#161b22;border:1px solid #2a313c;
border-radius:6px;padding:1px 6px;color:#e6edf3}li{margin:6px 0}</style></head><body><main>
<img src="logo.svg" alt=""><h1>This page needs your BlurIt access token</h1>
<p>Open the link that includes <code>?token=...</code> once. This browser then remembers it for a year.</p>
<p>To find the token, connect to the BlurIt PC with RustDesk and do one of these:</p><ul>
<li>Right-click the BlurIt tray icon and choose <b>Open control page</b>.</li>
<li>In PowerShell, in your BlurIt folder, run <code>.\\.venv\\Scripts\\python -m blurit --show-access</code></li>
<li>Open <code>%APPDATA%\\BlurIt\\config.json</code> and copy <code>web_token</code>.</li></ul>
</main></body></html>"""


def tailscale_addresses() -> list[str]:
    out = []
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            try:
                ip = ipaddress.ip_address(a.address.split("%")[0])
            except ValueError:
                continue
            if ip in TS_V4 or ip in TS_V6:
                out.append(str(ip))
    return out


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_handler(app):
    token = app.cfg.web_token

    class Handler(BaseHTTPRequestHandler):
        server_version = "BlurIt"
        protocol_version = "HTTP/1.1"   # reuse connections: no new handshake per camera frame
        disable_nagle_algorithm = True
        timeout = 60                    # drop idle connections

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        # ---- auth ----------------------------------------------------------
        def _authed(self, query) -> bool:
            supplied = (query.get("token", [""])[0]
                        or self.headers.get("X-BlurIt-Token", ""))
            if not supplied:
                c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
                if "blurit" in c:
                    supplied = c["blurit"].value
            return bool(supplied) and hmac.compare_digest(supplied, token)

        def _send(self, code, body: bytes, ctype="application/json", extra=None):
            zipped = (len(body) > 1024 and not ctype.startswith("image/")
                      and "gzip" in self.headers.get("Accept-Encoding", ""))
            if zipped:
                body = gzip.compress(body, 5)
            self.send_response(code)
            if zipped:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj).encode())

        # ---- routes --------------------------------------------------------
        def do_GET(self):
            url = urlparse(self.path)
            q = parse_qs(url.query)
            if url.path in ("/logo.svg", "/favicon.ico"):
                return self._send(200, logo.SVG.encode(), "image/svg+xml")
            if not self._authed(q):
                if url.path == "/":
                    return self._send(401, NEED_TOKEN, "text/html; charset=utf-8")
                return self._json({"error": "unauthorized"}, 401)
            if url.path == "/":
                extra = {}
                if "token" in q:  # remember it, and drop it from the address bar
                    extra["Set-Cookie"] = (f"blurit={token}; HttpOnly; SameSite=Strict; "
                                           f"Path=/; Max-Age=31536000")
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8", extra)
            if url.path == "/api/status":
                return self._json(app.status())
            if url.path == "/snapshot.jpg":
                app.controller.viewer_ping()          # keeps the camera on while watched
                _, jpg = app.camera.latest_jpeg()
                if jpg is None:
                    return self._json({"error": "camera starting"}, 503)
                return self._send(200, jpg, "image/jpeg")
            if url.path == "/api/pin":
                log.info("unlock PIN viewed from web (%s)", self.client_address[0])
                return self._json({"pin": app.cfg.unlock_pin})
            if url.path.startswith("/api/cameras/") and url.path.endswith(".jpg"):
                try:
                    jpg = app.camera.scan_jpeg(int(url.path[len("/api/cameras/"):-4]))
                except ValueError:
                    jpg = None
                if jpg is None:
                    return self._json({"error": "not found"}, 404)
                return self._send(200, jpg, "image/jpeg")
            if url.path == "/api/logs":
                from .logbuf import ring, tail
                try:
                    after = int(q.get("after", ["0"])[0])
                except ValueError:
                    after = 0
                last, lines = ring.since(after)
                sup = tail(app.config_path.parent / "supervisor.log", 60) if "full" in q else []
                return self._json({"pid": os.getpid(), "last": last, "lines": lines,
                                   "supervisor": sup})
            if url.path == "/api/backups":
                return self._json({"backups": backup.listing(app.config_path)})
            if url.path == "/api/backup/export":
                with_pin = q.get("pin", [""])[0] == "1"
                log.info("settings exported from web%s (%s)", " with the PIN" if with_pin else "",
                         self.client_address[0])
                name = f"blurit-settings-{time.strftime('%Y-%m-%d')}.json"
                return self._send(200, json.dumps(app.export_settings(with_pin), indent=2).encode(),
                                  extra={"Content-Disposition": f'attachment; filename="{name}"'})
            self._json({"error": "not found"}, 404)

        def _refuse(self, code, error):
            """Answer without reading the body, so this connection can't be reused."""
            self.close_connection = True
            self._send(code, json.dumps({"error": error}).encode(), extra={"Connection": "close"})

        def do_POST(self):
            url = urlparse(self.path)
            if not self._authed(parse_qs(url.query)):
                return self._refuse(401, "unauthorized")
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY:
                return self._refuse(413, "that file is too big to be BlurIt settings")
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json({"error": "bad json"}, 400)
            if not isinstance(body, dict):
                return self._json({"error": "bad request"}, 400)
            if url.path == "/api/mode":
                try:
                    app.controller.set_mode(body.get("mode"), source="web")
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
                log.info("mode set to %s from web (%s)", body.get("mode"), self.client_address[0])
                return self._json(app.status())
            if url.path == "/api/settings":
                try:
                    app.change_settings(body)
                except (ValueError, TypeError) as e:
                    return self._json({"error": str(e)}, 400)
                except OSError as e:
                    return self._cant_save(e)
                return self._json(app.status())
            if url.path.startswith("/api/backup/"):
                try:
                    return self._backup(url.path[len("/api/backup/"):], body)
                except (ValueError, TypeError) as e:
                    return self._json({"error": str(e)}, 400)
                except OSError as e:
                    return self._cant_save(e)
            if url.path == "/api/lock":
                log.warning("lock requested from web (%s)", self.client_address[0])
                app.lock_now("web")
                return self._json(app.status())
            if url.path == "/api/pin":
                try:
                    pin = app.change_pin(None if body.get("random") else body.get("pin"))
                except (ValueError, TypeError, AttributeError) as e:
                    return self._json({"error": str(e)}, 400)
                except OSError as e:
                    return self._cant_save(e)
                log.info("unlock PIN changed from web (%s)", self.client_address[0])
                return self._json({"pin": pin})
            if url.path == "/api/cameras/scan":
                app.camera.start_scan()
                return self._json(app.status())
            if url.path == "/api/update/check":
                app.updater.check()
                return self._json(app.status())
            if url.path == "/api/update/install":
                if not app.updater.install_async():
                    return self._json({"error": "an update is already running"}, 409)
                return self._json(app.status())
            if url.path == "/api/update/rollback":
                if not app.updater.rollback_async():
                    return self._json({"error": "no previous version to go back to"}, 409)
                return self._json(app.status())
            self._json({"error": "not found"}, 404)

        def _cant_save(self, e):
            log.error("can't write settings: %s", e)
            return self._json({"error": f"couldn't save, nothing was changed: {e.strerror or e}"}, 500)

        def _backup(self, action, body):
            if action == "create":
                app.backup_now()
            elif action == "delete":
                backup.delete(app.config_path, body.get("name"))
                log.info("settings backup deleted from web (%s)", self.client_address[0])
            elif action == "dismiss":
                app.notice = ""
            elif action == "reset":
                app.reset_settings()
            elif action in ("preview", "restore"):
                # a local copy by name, or the contents of a chosen file
                data = (backup.read(app.config_path, body["name"]) if "name" in body
                        else backup.parse(body.get("data")))
                machine = body.get("machine") is True
                if action == "preview":
                    return self._json(app.preview_restore(data, machine))
                app.restore_settings(data, machine, body.get("pin") is True)
            else:
                return self._json({"error": "not found"}, 404)
            return self._json(app.status())

    return Handler


class WebServer:
    def __init__(self, app):
        self.app = app
        self.cfg = app.cfg
        self._servers: dict[str, _Server] = {}
        self._stop = threading.Event()
        self.urls: list[str] = []

    def _wanted_addresses(self) -> list[str]:
        out = []
        for b in self.cfg.web_bind:
            if b == "tailscale":
                out += tailscale_addresses() + ["127.0.0.1"]
            else:
                out.append(b)
        return list(dict.fromkeys(out))

    def _bind_missing(self) -> None:
        handler = _make_handler(self.app)
        for addr in self._wanted_addresses():
            if addr in self._servers:
                continue
            try:
                srv_cls = _Server
                if ":" in addr:
                    import socket

                    class _V6(_Server):
                        address_family = socket.AF_INET6
                    srv_cls = _V6
                srv = srv_cls((addr, self.cfg.web_port), handler)
            except OSError as e:
                log.warning("web: cannot listen on %s:%s (%s)", addr, self.cfg.web_port, e)
                continue
            self._servers[addr] = srv
            threading.Thread(target=srv.serve_forever, name=f"web-{addr}", daemon=True).start()
            host = f"[{addr}]" if ":" in addr else addr
            url = f"http://{host}:{self.cfg.web_port}/"
            self.urls.append(url)
            log.info("web control page: %s?token=<token from config>", url)

    def start(self) -> None:
        def loop():
            while not self._stop.is_set():
                try:
                    self._bind_missing()  # picks up Tailscale if it comes up later
                except Exception:
                    log.exception("web bind failed")
                self._stop.wait(15)
        threading.Thread(target=loop, name="web-binder", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        for s in self._servers.values():
            s.shutdown()
