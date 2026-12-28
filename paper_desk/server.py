"""Local web server for the paper desk (http://127.0.0.1:8000). Paper trading only.

  python paper_desk/server.py            # live Kite data (falls back to waiting for login)
  python paper_desk/server.py --port 8000

The Kite developer app's redirect URL should be http://127.0.0.1:8000/ (the
repo's kite_auth_flow.py default); this server then completes the login itself.
Only listens on 127.0.0.1. POST requests need the X-Desk header, so other web
pages cannot drive the desk.
"""
from __future__ import annotations

import argparse
import json
import math
import mimetypes
import sys
import threading
import time
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from feed import KiteFeed  # noqa: E402
from demo_feed import DemoFeed  # noqa: E402
from engine import PaperDesk  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"


def clean(obj):
    """JSON-safe copy: numpy scalars to Python, NaN/inf to None, dates to text."""
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [clean(v) for v in obj]
    if hasattr(obj, "item") and not isinstance(obj, (str, bytes)):
        try:
            obj = obj.item()
        except Exception:
            pass
    if isinstance(obj, float):
        return None if math.isnan(obj) or math.isinf(obj) else obj
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    return obj


class App:
    def __init__(self):
        self.live_feed = KiteFeed()
        self.live = PaperDesk(self.live_feed, mode="LIVE", clock_gates=True)
        self.sim = None
        self.active = "LIVE"
        self.live_feed.connect()

    def desk(self):
        return self.sim if self.active == "SIMULATED" and self.sim else self.live

    def state(self):
        d = self.desk()
        snap = d.snapshot()
        snap["feed"] = d.feed.status()
        snap["active"] = self.active
        return clean(snap)

    def control(self, body):
        action = body.get("action")
        d = self.desk()
        if action == "mode":
            want = body.get("mode")
            if want == "SIMULATED":
                if self.sim is None:
                    self.sim = PaperDesk(DemoFeed(), mode="SIMULATED", clock_gates=False)
                self.active = "SIMULATED"
            else:
                if self.sim:
                    self.sim.stop()
                self.active = "LIVE"
            return {"ok": True}
        if action == "start":
            if d is self.live and not self.live_feed.connected and not self.live_feed.connect():
                return {"ok": False, "error": self.live_feed.error}
            d.start()
        elif action == "stop":
            d.stop()
        elif action == "reset":
            d.reset()
        elif action == "close_all":
            d.close_all()
        elif action == "toggle":
            key = body.get("strategy")
            if key in d.settings["strategies"]:
                d.settings["strategies"][key] = bool(body.get("value"))
                d.save_settings()
        elif action == "settings":
            cap = float(body.get("capital", d.settings["capital"]))
            risk = float(body.get("risk_pct", d.settings["risk_pct"] * 100)) / 100
            if not (1000 <= cap <= 10_000_000) or not (0.005 <= risk <= 0.10):
                return {"ok": False, "error": "Capital 1,000-1,00,00,000; risk 0.5%-10%"}
            d.settings["capital"], d.settings["risk_pct"] = cap, risk
            d.save_settings()
        elif action == "reconnect":
            ok = self.live_feed.connect()
            return {"ok": ok, "error": self.live_feed.error}
        else:
            return {"ok": False, "error": "unknown action"}
        return {"ok": True}


APP: App | None = None


class Handler(BaseHTTPRequestHandler):
    server_version = "PaperDesk/1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        qs = parse_qs(url.query)
        if url.path == "/" and "request_token" in qs:      # Kite login redirect
            ok = APP.live_feed.complete_login(qs["request_token"][0])
            self._send(302, b"", "text/plain", {"Location": "/#connect" + ("" if ok else "?login=failed")})
            return
        if url.path == "/api/kite/login":
            login = APP.live_feed.login_url()
            if not login:
                self._send(400, {"error": "No Kite API key found"})
            else:
                self._send(302, b"", "text/plain", {"Location": login})
            return
        if url.path == "/api/state":
            self._send(200, APP.state())
            return
        if url.path == "/api/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while True:
                    payload = json.dumps(APP.state())
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    time.sleep(1)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return
        name = "index.html" if url.path in ("/", "/index.html") else url.path.lstrip("/")
        path = (STATIC / name).resolve()
        if STATIC.resolve() not in path.parents or not path.is_file():
            self._send(404, {"error": "not found"})
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self._send(200, path.read_bytes(), ctype)

    def do_POST(self):
        if self.headers.get("X-Desk") != "1" or "json" not in (self.headers.get("Content-Type") or ""):
            self._send(403, {"error": "forbidden"})
            return
        length = min(int(self.headers.get("Content-Length") or 0), 10_000)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._send(400, {"error": "bad json"})
            return
        if urlparse(self.path).path != "/api/control":
            self._send(404, {"error": "not found"})
            return
        self._send(200, clean(APP.control(body)))


def main():
    global APP
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--autostart", action="store_true", help="start the live paper engine at launch")
    args = ap.parse_args()
    APP = App()
    if args.autostart:
        def wait_then_start():
            # Retry every minute until Kite accepts the session (e.g. after the
            # morning token is copied in), then start the live paper engine.
            while not APP.live.running:
                if APP.live_feed.connected or APP.live_feed.connect():
                    APP.live.start()
                    print("Live paper engine started (Kite connected)")
                    return
                time.sleep(60)
        threading.Thread(target=wait_then_start, daemon=True, name="autostart").start()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    print(f"Paper desk on http://127.0.0.1:{args.port}  (paper trading only, no orders)")
    print("Kite:", {k: v for k, v in APP.live_feed.status().items() if k != "error"},
          "|", APP.live_feed.error or "connected")
    server.serve_forever()


if __name__ == "__main__":
    main()
