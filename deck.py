#!/usr/bin/env python3
"""Deck daemon (laptop side).

Two servers, both small:
- The Hub page server, on the laptop's LAN address, answers only the Hub and serves one static file.
  It exists only while the deck is showing.
- The editor server, on 127.0.0.1 only, serves the editor page and a token-protected JSON API.
  The API can place existing actions in squares and add "open app" / "open link" actions.
  It can never add a shell command: those live in actions.json and are edited by hand.

Run: ./run.sh [--cast]
"""
import argparse
import errno
import hmac
import http.server
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import pychromecast
from pychromecast.controllers import BaseController
from pychromecast.error import PyChromecastError

ROOT = Path(__file__).resolve().parent
STATE_DIR = Path.home() / "Library" / "Application Support" / "Deck"


def load_config() -> dict:
    for candidate in (STATE_DIR / "config.json", ROOT / "config.json"):
        if candidate.exists():
            return json.loads(candidate.read_text())
    raise SystemExit(
        f"No config.json found in {STATE_DIR} or {ROOT}.\n"
        "Run ./setup.sh to discover your Nest Hub and configure your Google Cast App ID."
    )


CONFIG = load_config()
HUB = dict(CONFIG["hub"])
APP_ID = CONFIG["app_id"]
NS = "urn:x-cast:com.deck.app"
BACKDROP = "E8C28D3C"  # the Hub's photo frame: the only app the deck will replace
EDITOR_PORT = int(CONFIG.get("editor_port", 8767))
REFRESH = int(CONFIG.get("refresh_seconds", 15))
ENV = {**os.environ, "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}
COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
APP_DIRS = [Path("/Applications"), Path("/Applications/Utilities"), Path("/System/Applications"),
            Path("/System/Applications/Utilities"), Path.home() / "Applications"]
TAP_KEYS = ("run", "app", "url")


def log(*args) -> None:
    print(time.strftime("%H:%M:%S"), *args, flush=True)


def write_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def installed_apps() -> list[str]:
    names: set[str] = set()
    for folder in APP_DIRS:
        if folder.is_dir():
            names.update(p.stem for p in folder.glob("*.app"))
    return sorted(names, key=str.lower)


def shell(cmd: str, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True, timeout=timeout, env=ENV)


def perform(action: dict) -> bool:
    """Run an action on this laptop. Returns True when it succeeded."""
    try:
        if "app" in action:
            app_name = action["app"]
            if not isinstance(app_name, str) or not app_name or app_name.startswith("-"):
                return False
            result = subprocess.run(["/usr/bin/open", "-a", app_name], capture_output=True, timeout=15)
        elif "url" in action:
            url = action["url"]
            parsed = urlparse(url) if isinstance(url, str) else None
            if not parsed or parsed.scheme not in ("http", "https") or not parsed.netloc or url.startswith("-"):
                return False
            result = subprocess.run(["/usr/bin/open", url], capture_output=True, timeout=15)
        elif "run" in action:
            result = shell(action["run"], 15)
        else:
            return True
        return result.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def read_value(action: dict) -> str:
    try:
        lines = shell(action["value"], 5).stdout.strip().splitlines()
    except (subprocess.TimeoutExpired, OSError):
        return "–"
    return (lines[0].strip()[:24] if lines else "") or "–"


class BadRequest(Exception):
    pass


class Store:
    """Actions, the layout of squares, and the last value read for each info square."""

    def __init__(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.user_path = STATE_DIR / "actions.user.json"
        self.layout_path = STATE_DIR / "layout.json"
        self.values: dict[str, str] = {}
        self.values_at = 0.0
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.actions: dict[str, dict] = {}
        self.load_actions()
        # Two screens: "default", and "meet" which takes over while Chrome has a Meet call open.
        saved = json.loads(self.layout_path.read_text()) if self.layout_path.exists() else {}
        if "cols" in saved:  # older single-layout file
            saved = {"default": saved}
        self.layouts = {
            "default": self.clean_layout(saved.get("default") or json.loads((ROOT / "layout.default.json").read_text())),
            "meet": self.clean_layout(saved.get("meet") or json.loads((ROOT / "layout.meet.default.json").read_text())),
        }
        self.active = "default"

    @property
    def layout(self) -> dict:
        return self.layouts[self.active]

    def detect_screen(self) -> None:
        """Pick the screen to show: "meet" while the meet_detect command succeeds."""
        cmd = CONFIG.get("meet_detect")
        if not cmd:
            return
        try:
            in_call = shell(cmd, 5).returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            return
        screen = "meet" if in_call else "default"
        if screen != self.active:
            log("switching to the", screen, "screen")
            self.active = screen

    def load_actions(self) -> None:
        actions_path = STATE_DIR / "actions.json"
        if not actions_path.exists():
            actions_path = ROOT / "actions.json"
        actions = {a["id"]: a for a in json.loads(actions_path.read_text())}
        for a in self.read_user_actions():
            actions.setdefault(a["id"], a)
        self.actions = actions

    def read_user_actions(self) -> list[dict]:
        """Actions added in the editor. Only 'open app' and 'open link' are honoured from this file."""
        if not self.user_path.exists():
            return []
        out = []
        for a in json.loads(self.user_path.read_text()):
            kind = "app" if "app" in a else "url" if "url" in a else None
            if kind and isinstance(a.get("id"), str) and isinstance(a.get("label"), str):
                out.append({"id": a["id"], "label": a["label"][:18], kind: a[kind],
                            "group": "Apps" if kind == "app" else "Links", "user": True})
        return out

    def clean_layout(self, layout: dict) -> dict:
        try:
            cols = min(6, max(2, int(layout.get("cols", 4))))
            rows = min(4, max(1, int(layout.get("rows", 3))))
        except (TypeError, ValueError, AttributeError) as e:
            raise BadRequest("cols and rows must be numbers") from e
        raw = layout.get("squares")
        raw = raw if isinstance(raw, list) else []
        squares = []
        for i in range(cols * rows):
            s = raw[i] if i < len(raw) and isinstance(raw[i], dict) else {}
            action = s.get("action") if s.get("action") in self.actions else None
            color = s.get("color") if action and isinstance(s.get("color"), str) and COLOR.match(s["color"]) else None
            squares.append({"action": action, "color": color})
        return {"cols": cols, "rows": rows, "squares": squares}

    def save_layout(self, layout: dict, screen="default") -> None:
        if screen not in self.layouts:
            raise BadRequest("Unknown screen")
        with self.lock:
            self.layouts[screen] = self.clean_layout(layout)
            write_json(self.layout_path, self.layouts)

    def add_app(self, name) -> str:
        if not isinstance(name, str) or name not in installed_apps():
            raise BadRequest("That app is not installed on this laptop")
        action_id = "app:" + name
        with self.lock:
            if action_id not in self.actions:
                self.write_user(self.read_user_actions() + [{"id": action_id, "label": name[:18], "app": name}])
        return action_id

    def add_link(self, label, url) -> str:
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 18:
            raise BadRequest("Give the link a name of 1 to 18 characters")
        parsed = urlparse(url) if isinstance(url, str) else None
        if not parsed or parsed.scheme not in ("http", "https") or not parsed.netloc or len(url) > 2000:
            raise BadRequest("The link must start with https:// or http://")
        action_id = "url:" + secrets.token_hex(4)
        with self.lock:
            self.write_user(self.read_user_actions() + [{"id": action_id, "label": label.strip(), "url": url}])
        return action_id

    def remove_user_action(self, action_id) -> None:
        with self.lock:
            if not self.actions.get(action_id, {}).get("user"):
                raise BadRequest("Only actions added in the editor can be removed here")
            self.write_user([a for a in self.read_user_actions() if a["id"] != action_id])
            for screen in self.layouts:
                self.save_layout(self.layouts[screen], screen)

    def write_user(self, actions: list[dict]) -> None:
        write_json(self.user_path, [{k: v for k, v in a.items() if k in ("id", "label", "app", "url")} for a in actions])
        self.load_actions()

    def action_at(self, index: int) -> dict | None:
        with self.lock:
            squares = self.layout["squares"]
            if 0 <= index < len(squares) and squares[index]["action"]:
                return self.actions.get(squares[index]["action"])
        return None

    def refresh_values(self, max_age: float = 0) -> None:
        if time.time() - self.values_at < max_age:
            return
        with self.lock:
            wanted = {s["action"] for layout in self.layouts.values() for s in layout["squares"] if s["action"]}
            todo = [self.actions[i] for i in wanted if "value" in self.actions.get(i, {})]
        results = list(self.pool.map(read_value, todo))
        with self.lock:
            self.values.update({a["id"]: v for a, v in zip(todo, results)})
            self.values_at = time.time()

    def hub_state(self) -> dict:
        """What the Hub gets: labels, values, colors. Never a command."""
        with self.lock:
            squares = []
            for s in self.layout["squares"]:
                a = self.actions.get(s["action"]) if s["action"] else None
                if not a:
                    squares.append(None)
                    continue
                sq = {"label": a["label"], "tap": any(k in a for k in TAP_KEYS)}
                color = s["color"] or a.get("color")
                if color:
                    sq["color"] = color
                if "builtin" in a:
                    sq["builtin"] = a["builtin"]
                elif "value" in a:
                    # A value may end with " #rrggbb" to tint the square (for example red when muted).
                    text, _, tint = self.values.get(a["id"], "…").rpartition(" ")
                    if text and COLOR.match(tint):
                        sq["value"] = text
                        sq["color"] = s["color"] or tint
                    else:
                        sq["value"] = self.values.get(a["id"], "…")
                squares.append(sq)
            return {"type": "state", "screen": self.active, "cols": self.layout["cols"], "rows": self.layout["rows"],
                    "squares": squares}

    def editor_state(self) -> dict:
        with self.lock:
            actions = [{"id": a["id"], "label": a["label"], "group": a.get("group", "Other"),
                        "info": "builtin" in a or "value" in a, "builtin": a.get("builtin"),
                        "tap": any(k in a for k in TAP_KEYS), "user": bool(a.get("user")), "color": a.get("color")}
                       for a in self.actions.values()]
            return {"layouts": self.layouts, "active": self.active, "actions": actions, "values": dict(self.values)}


class Channel(BaseController):
    def __init__(self, on_tap, on_shown) -> None:
        super().__init__(NS, APP_ID)
        self.on_tap = on_tap
        self.on_shown = on_shown

    def receive_message(self, _message, data) -> bool:
        if not isinstance(data, dict):
            return True
        if data.get("type") == "tap" and isinstance(data.get("i"), int):
            self.on_tap(data["i"], data.get("screen"))
        elif data.get("type") == "debug":
            log("hub touch:", json.dumps({k: str(v)[:40] for k, v in data.items() if k != "type"}))
        elif data.get("type") == "shown":
            self.on_shown(data.get("squares"))
        return True


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((HUB["host"], 8009))
        return s.getsockname()[0]
    finally:
        s.close()


def discover_hub() -> str | None:
    """Find the Hub's current address by its Cast ID (its DHCP address can change)."""
    casts, browser = pychromecast.get_listed_chromecasts(uuids=[uuid.UUID(HUB["uuid"])], discovery_timeout=8)
    try:
        return casts[0].cast_info.host if casts else None
    finally:
        browser.stop_discovery()


class Caster(threading.Thread):
    """Keeps the deck showing on the Hub while `want` is True."""

    def __init__(self, store: Store) -> None:
        super().__init__(daemon=True)
        self.store = store
        self.want = False
        self.wake = threading.Event()
        self.busy = threading.Lock()
        self.cast: pychromecast.Chromecast | None = None
        self.channel: Channel | None = None
        self.page_server: http.server.ThreadingHTTPServer | None = None
        self.verified = False  # the Hub loaded the page from this laptop during this launch
        self.acked = False     # the page answered over the Cast channel
        self.status = "off"
        self.warning: str | None = None
        self.address_warning: str | None = None
        self.hub_app: str | None = None
        self.page_served_at = 0.0
        self.last_push = 0.0
        self.next_launch = 0.0
        self.launched_at = 0.0
        self.dirty = False

    def set(self, on: bool) -> None:
        self.want = bool(on)
        self.next_launch = 0.0
        if not on:
            self.warning = None
        self.wake.set()

    def poke(self) -> None:
        self.dirty = True
        self.wake.set()

    def run(self) -> None:
        while True:
            try:
                with self.busy:
                    self.step()
            except Exception as e:  # Hub rebooted, Wi-Fi dropped, laptop just woke up
                log("cast error:", repr(e))
                self.warning = "Can't reach the Hub. Retrying."
                self.status = "retrying"
                self.drop_connection()
            self.wake.wait(3)
            self.wake.clear()

    def step(self) -> None:
        if not self.want:
            if self.cast or self.page_server:
                self.stop_showing()
            self.status = "off"
            return
        if not self.page_server:
            self.start_page_server()
        if not self.cast:
            self.connect()
        status = self.cast.status
        app = status.app_id if status else None
        now = time.time()
        if app == APP_ID:
            if not self.verified:
                log("the deck is up from an earlier run; relaunching so this run can verify it")
                self.cast.quit_app()
                time.sleep(3)
                return
            self.status = "showing" if self.acked else "starting"
            if not self.acked and now - self.launched_at > 20:
                self.warning = "The Hub loaded the page but it is not answering."
            if self.dirty or not self.acked or now - self.last_push >= REFRESH:
                self.push()
        elif app in (None, BACKDROP):
            self.verified = False
            if now >= self.next_launch:
                self.launch()
            else:
                self.status = "retrying"
        else:
            # Someone is using the Hub for something else. Leave it alone until it is idle again.
            self.verified = False
            self.status = "busy"
            self.hub_app = status.display_name

    def connect(self) -> None:
        try:
            cast = self.open(HUB["host"])
        except Exception:
            host = discover_hub()
            if not host or host == HUB["host"]:
                raise
            log("hub moved to", host)
            HUB["host"] = host
            cast = self.open(host)
        self.channel = Channel(self.on_tap, self.on_shown)
        cast.register_handler(self.channel)
        self.cast = cast
        if self.warning == "Can't reach the Hub. Retrying.":
            self.warning = None

    @staticmethod
    def open(host: str) -> pychromecast.Chromecast:
        cast = pychromecast.get_chromecast_from_host((host, 8009, uuid.UUID(HUB["uuid"]), "Google Nest Hub", HUB["name"]))
        try:
            cast.wait(timeout=10)
        except Exception:
            cast.disconnect(timeout=1)
            raise
        return cast

    def launch(self) -> None:
        self.status = "starting"
        started = time.time()
        log("launching on", HUB["name"])
        try:
            self.cast.start_app(APP_ID)
        except PyChromecastError as e:
            log("launch refused:", e)
            self.warning = "The Hub refused to open the deck. Check the app and the test device in the Cast console."
            self.next_launch = time.time() + 30
            self.status = "retrying"
            return
        while self.want and time.time() < started + 20 and self.page_served_at < started:
            time.sleep(0.25)
        if not self.want:
            return
        if self.page_served_at < started:
            log("the hub did not load the page from this laptop; quitting the app")
            self.warning = self.address_warning or (
                "The Hub opened the app but did not load the page from this laptop. "
                f"The receiver URL in the Cast console must be {CONFIG['receiver_url']}")
            self.cast.quit_app()
            self.next_launch = time.time() + 30
            self.status = "retrying"
            return
        self.verified = True
        self.acked = False
        self.warning = None
        self.launched_at = time.time()
        self.dirty = True

    def push(self) -> None:
        if NS not in self.cast.socket_client.app_namespaces:
            # The page has not opened its message channel yet. Sending now would make
            # pychromecast relaunch the app, so wait for the next tick.
            return
        self.store.detect_screen()
        self.store.refresh_values()
        self.channel.send_message(self.store.hub_state())
        self.last_push = time.time()
        self.dirty = False

    def on_shown(self, count) -> None:
        if not self.acked:
            log(f"hub is showing {count} squares")
        self.acked = True
        self.warning = None

    def on_tap(self, index: int, screen) -> None:
        threading.Thread(target=self.tap, args=(index, screen), daemon=True).start()

    def tap(self, index: int, screen) -> None:
        # Ignore a tap made on a screen that has since been swapped out.
        action = self.store.action_at(index) if self.verified and screen == self.store.active else None
        if not action:
            log("tap", index, "ignored (screen", screen, "active", self.store.active, ")")
            return
        log("tap", index, repr(action["label"]), "received")
        ok = perform(action)
        log("tap", index, repr(action["label"]), "ok" if ok else "failed")
        try:
            self.channel.send_message({"type": "result", "i": index, "ok": ok})
        except Exception:
            pass
        time.sleep(0.3)
        self.poke()

    def start_page_server(self) -> None:
        url = urlparse(CONFIG["receiver_url"])
        host, port = url.hostname, url.port or 80
        handler = self.page_handler()
        try:
            server = http.server.ThreadingHTTPServer((host, port), handler)
            self.address_warning = None
        except OSError as e:
            if e.errno != errno.EADDRNOTAVAIL:
                raise
            ip = lan_ip()
            server = http.server.ThreadingHTTPServer((ip, port), handler)
            self.address_warning = (f"This laptop's network address changed. In the Cast console, set the receiver URL "
                                    f"to http://{ip}:{port}/ (or reserve {host} for this laptop on your router).")
            log(self.address_warning)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.page_server = server

    def page_handler(self):
        caster = self

        class Page(http.server.BaseHTTPRequestHandler):
            """Serves exactly one static file, only to the Hub."""

            def do_GET(self) -> None:  # noqa: N802
                if self.client_address[0] != HUB["host"] or self.path.split("?")[0] not in ("/", "/index.html"):
                    self.send_error(404)
                    return
                body = (ROOT / "hub" / "index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                caster.page_served_at = time.time()
                log("hub loaded the page")

            def log_message(self, *_args) -> None:
                pass

        return Page

    def drop_connection(self) -> None:
        try:
            if self.cast:
                self.cast.disconnect(timeout=2)
        except Exception:
            pass
        self.cast = None
        self.channel = None
        self.verified = False

    def stop_showing(self) -> None:
        if self.cast:
            try:
                if self.cast.status and self.cast.status.app_id == APP_ID:
                    self.cast.quit_app()
                    time.sleep(1)
            except Exception:
                pass
        self.drop_connection()
        if self.page_server:
            self.page_server.shutdown()
            self.page_server.server_close()
            self.page_server = None
        log("stopped showing")

    def summary(self) -> dict:
        return {"hub": HUB["name"], "want": self.want, "status": self.status,
                "hub_app": self.hub_app if self.status == "busy" else None,
                "warning": self.warning or self.address_warning}


def load_token() -> str:
    path = STATE_DIR / "token"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32))
    os.chmod(path, 0o600)
    return path.read_text().strip()


def make_editor(store: Store, caster: Caster, token: str):
    hosts = {f"127.0.0.1:{EDITOR_PORT}", f"localhost:{EDITOR_PORT}"}
    origins = {"http://" + h for h in hosts}
    csp = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
           "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

    class Editor(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            pass

        def host_ok(self) -> bool:
            # Blocks DNS rebinding: a page on another site cannot reach this server under its own name.
            return self.headers.get("Host") in hosts

        def authed(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is not None and origin not in origins:
                return False
            given = self.headers.get("X-Deck-Token", "")
            return hmac.compare_digest(given.encode("utf-8", "replace"), token.encode())

        def reply(self, code: int, data) -> None:
            body = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def state(self) -> dict:
            store.refresh_values(max_age=REFRESH)
            return {**caster.summary(), **store.editor_state()}

        def do_GET(self) -> None:  # noqa: N802
            if not self.host_ok():
                return self.send_error(403)
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                body = (ROOT / "editor" / "index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Security-Policy", csp)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif not self.authed():
                self.reply(401, {"error": "Open the editor from the Deck menu bar icon"})
            elif path == "/api/state":
                self.reply(200, self.state())
            elif path == "/api/apps":
                self.reply(200, {"apps": installed_apps()})
            else:
                self.send_error(404)

        def do_POST(self) -> None:  # noqa: N802
            if not self.host_ok():
                return self.send_error(403)
            if not self.authed():
                return self.reply(401, {"error": "Open the editor from the Deck menu bar icon"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0:
                    return self.reply(400, {"error": "Bad request"})
                if length > 65536:
                    return self.reply(413, {"error": "Too large"})
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise BadRequest("Expected a JSON object")
                path = self.path.split("?")[0]
                if path == "/api/layout":
                    store.save_layout(body, body.get("screen", "default"))
                    caster.poke()
                elif path == "/api/cast":
                    caster.set(body.get("on") is True)
                elif path == "/api/test":
                    action = store.actions.get(body.get("action"))
                    if not action:
                        raise BadRequest("Unknown action")
                    ok = perform(action)
                    log("test", repr(action["label"]), "ok" if ok else "failed")
                    store.values_at = 0
                    caster.poke()
                    return self.reply(200, {"ok": ok})
                elif path == "/api/actions/add":
                    if body.get("type") == "app":
                        new_id = store.add_app(body.get("name"))
                    elif body.get("type") == "url":
                        new_id = store.add_link(body.get("label"), body.get("url"))
                    else:
                        raise BadRequest("Only apps and links can be added here")
                    return self.reply(200, {"id": new_id, **self.state()})
                elif path == "/api/actions/remove":
                    store.remove_user_action(body.get("id"))
                    caster.poke()
                else:
                    return self.send_error(404)
                self.reply(200, self.state())
            except BadRequest as e:
                self.reply(400, {"error": str(e)})
            except (ValueError, json.JSONDecodeError):
                self.reply(400, {"error": "Bad request"})

    return Editor


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cast", action="store_true", help="start showing on the Hub right away")
    parser.add_argument("--watch-parent", action="store_true", help="exit when the parent process goes away")
    args = parser.parse_args()

    store = Store()
    caster = Caster(store)
    caster.start()
    if args.cast:
        caster.set(True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", EDITOR_PORT), make_editor(store, caster, load_token()))
    stopping = threading.Event()

    def shutdown() -> None:
        if stopping.is_set():
            return
        stopping.set()
        caster.want = False
        with caster.busy:
            caster.stop_showing()
        server.shutdown()

    def on_signal(*_args) -> None:
        threading.Thread(target=shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    if args.watch_parent:
        parent = os.getppid()

        def watch() -> None:
            while os.getppid() == parent:
                time.sleep(2)
            shutdown()

        threading.Thread(target=watch, daemon=True).start()

    log(f"editor at http://127.0.0.1:{EDITOR_PORT}/ ; hub {HUB['name']} at {HUB['host']}")
    server.serve_forever()
    log("bye")


if __name__ == "__main__":
    main()
