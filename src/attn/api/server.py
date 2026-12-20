"""attnd's local API (技术方案 1, 8): HTTP + WebSocket on 127.0.0.1 only.

The contract M2 builds on is written down in docs/notes/M1.md (「本地 API」).

Security: binds to 127.0.0.1; every request must carry Host 127.0.0.1:<port> or
localhost:<port> (DNS rebinding); WebSocket upgrades and every POST/DELETE must come
without an Origin (native clients) or from an allowed origin (the island, this
server's own pages, the Vite dev server). No CORS headers are sent, so other web
pages cannot read responses.
"""
from __future__ import annotations

import json
import logging
import os
import re
import socket
import sqlite3
import threading
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from attn import live, paths, store, today
from attn.api import ws
from attn.api.hub import StateHub
from attn.rules import config as rules_config
from attn.rules import engine as eng
from attn.rules import facts

log = logging.getLogger(__name__)

DEFAULT_PORT = 47821
ENV_PORT = "ATTN_PORT"
ENV_ORIGINS = "ATTN_API_ORIGINS"  # extra allowed origins, comma separated
API_VERSION = 1
PUSH_INTERVAL_S = 1.0
PING_EVERY_S = 15.0
MAX_BODY = 16 * 1024
MAX_MUTE_MIN = 24 * 60
BASE_ORIGINS = ("tauri://localhost", "http://tauri.localhost", "https://tauri.localhost",
                "http://localhost:1420", "http://127.0.0.1:1420")
_ALERT_ACTION = re.compile(r"^/api/alerts/(\d+)/action$")


def port_from_env() -> int:
    raw = os.environ.get(ENV_PORT, "")
    return int(raw) if raw.isdigit() and int(raw) < 65536 else DEFAULT_PORT  # 0: any free port (tests)


def info_path() -> Path:
    return paths.attn_home() / "api.json"


def _strip_ts(value: object) -> object:
    if isinstance(value, dict):
        return {k: _strip_ts(v) for k, v in value.items() if k != "ts"}
    if isinstance(value, list):
        return [_strip_ts(v) for v in value]
    return value


class Api:
    """What the handlers need; kept apart from the socket plumbing so it is easy to test."""

    def __init__(self, hub: StateHub, db: Path, clock: Callable[[], int] = store.now_ms) -> None:
        self.hub = hub
        self.db = db
        self.clock = clock

    def snapshot(self) -> dict:
        """Engine state + what the foreground sampler sees right now + collector health."""
        state = self.hub.state() or {"ts": self.clock(), "ready": False}
        state.setdefault("ready", True)
        state["api_version"] = API_VERSION
        state["foreground"] = live.read_sample()
        state["collect"] = live.read_collect()
        state["paused"] = paths.is_paused()
        if state["foreground"]:
            with _conn(self.db, read_only=True) as conn:
                live.describe_focus(conn, state, self.clock())
        else:
            state["recent_focus"] = []
        return state

    def today(self) -> dict:
        now = self.clock()
        with _conn(self.db, read_only=True) as c:
            c.execute("BEGIN")
            return today.summary(c, now, live.current_visit(now, paths.is_paused()))

    def alerts(self, since: int) -> list[dict]:
        with _conn(self.db, read_only=True) as c:
            return eng.list_alerts(c, since)

    def set_action(self, alert_id: int, action: str) -> bool:
        with _conn(self.db) as c:
            return eng.set_user_action(c, alert_id, action)

    def mute(self, minutes: int | None) -> int | None:
        until = None if minutes is None else self.clock() + minutes * 60_000
        with _conn(self.db) as c:
            facts.set_mute(c, until)
        return until


class _conn:
    def __init__(self, db: Path, read_only: bool = False) -> None:
        self._c = store.connect(db, read_only=read_only)

    def __enter__(self):
        return self._c

    def __exit__(self, *exc) -> None:
        self._c.close()


# ---------------------------------------------------------------- handler

class Handler(BaseHTTPRequestHandler):
    server_version = "attnd"
    protocol_version = "HTTP/1.1"
    api: Api
    port: int
    origins: frozenset[str]
    stop: threading.Event

    def log_message(self, fmt: str, *args) -> None:  # requests are not logged: URLs may carry ids
        pass

    # ------------------------------------------------------------ guards

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or origin in self.origins

    def _send(self, status: int, body: object, content_type: str = "application/json") -> None:
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: HTTPStatus, message: str) -> None:
        self._send(status, {"ok": False, "error": message})

    def _body(self) -> dict | None:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            return None
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def _guard(self, write: bool) -> bool:
        if not self._host_ok():
            self._error(HTTPStatus.FORBIDDEN, "bad host")
            return False
        if write and not self._origin_ok():
            self._error(HTTPStatus.FORBIDDEN, "bad origin")
            return False
        return True

    # ------------------------------------------------------------ routes

    def do_GET(self) -> None:  # noqa: N802
        if not self._guard(write=False):
            return
        url = urlparse(self.path)
        if url.path == "/ws":
            self._websocket()
        elif url.path in ("/", "/status"):
            self._send(HTTPStatus.OK, _static("status.html"), "text/html")
        elif url.path == "/api/health":
            self._send(HTTPStatus.OK, {"ok": True, "api_version": API_VERSION})
        elif url.path == "/api/state":
            self._send(HTTPStatus.OK, self.api.snapshot())
        elif url.path == "/api/triggers":
            self._send(HTTPStatus.OK, {"triggers": self.api.hub.triggers()})
        elif url.path == "/api/alerts":
            since = parse_qs(url.query).get("since", ["0"])[0]
            self._send(HTTPStatus.OK, {"alerts": self.api.alerts(int(since) if since.isdigit() else 0)})
        elif url.path == "/api/config/rules":
            self._send(HTTPStatus.OK, rules_config.as_dict(rules_config.load()))
        else:
            self._error(HTTPStatus.NOT_FOUND, "not found")

    def do_POST(self) -> None:  # noqa: N802
        if not self._guard(write=True):
            return
        path = urlparse(self.path).path
        body = self._body()
        if body is None:
            self._error(HTTPStatus.BAD_REQUEST, "body must be a JSON object")
            return
        m = _ALERT_ACTION.match(path)
        if m:
            action = body.get("action")
            if action not in eng.USER_ACTIONS:
                self._error(HTTPStatus.BAD_REQUEST, "action must be go_back, ack, pass or none")
                return
            ok = self.api.set_action(int(m.group(1)), action)
            self._send(HTTPStatus.OK if ok else HTTPStatus.NOT_FOUND, {"ok": ok})
        elif path == "/api/mute":
            minutes = body.get("minutes", 60)
            if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 < minutes <= MAX_MUTE_MIN:
                self._error(HTTPStatus.BAD_REQUEST, f"minutes must be 1–{MAX_MUTE_MIN}")
                return
            self._send(HTTPStatus.OK, {"ok": True, "muted_until": self.api.mute(minutes)})
        else:
            self._error(HTTPStatus.NOT_FOUND, "not found")

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._guard(write=True):
            return
        if urlparse(self.path).path == "/api/mute":
            self.api.mute(None)
            self._send(HTTPStatus.OK, {"ok": True, "muted_until": None})
        else:
            self._error(HTTPStatus.NOT_FOUND, "not found")

    # ------------------------------------------------------------ websocket

    def _websocket(self) -> None:
        key = self.headers.get("Sec-WebSocket-Key")
        if self.headers.get("Upgrade", "").lower() != "websocket" or not key:
            self._error(HTTPStatus.BAD_REQUEST, "websocket upgrade expected")
            return
        if not self._origin_ok():
            self._error(HTTPStatus.FORBIDDEN, "bad origin")
            return
        self.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", ws.accept_key(key))
        self.end_headers()
        self.close_connection = True
        closed = threading.Event()
        lock = threading.Lock()

        def send(frame: bytes) -> bool:
            with lock:
                try:
                    self.wfile.write(frame)
                    self.wfile.flush()
                    return True
                except OSError:
                    closed.set()
                    return False

        reader = threading.Thread(target=self._ws_reader, args=(send, closed), daemon=True,
                                  name="attn-ws-read")
        reader.start()
        last, idle = None, 0.0
        while not closed.is_set() and not self.stop.is_set():
            snap = self.api.snapshot()
            digest = json.dumps(_strip_ts(snap), sort_keys=True, ensure_ascii=False)
            if digest != last:
                last, idle = digest, 0.0
                if not send(ws.text(json.dumps({"type": "state", "data": snap}, ensure_ascii=False))):
                    break
            elif idle >= PING_EVERY_S:
                idle = 0.0
                if not send(ws.encode(ws.OP_PING)):
                    break
            closed.wait(PUSH_INTERVAL_S)
            idle += PUSH_INTERVAL_S
        send(ws.encode(ws.OP_CLOSE))

    def _ws_reader(self, send: Callable[[bytes], bool], closed: threading.Event) -> None:
        try:
            while not closed.is_set():
                opcode, data = ws.read_frame(self.rfile)
                if opcode == ws.OP_CLOSE:
                    break
                if opcode == ws.OP_PING:
                    send(ws.encode(ws.OP_PONG, data))
                elif opcode == ws.OP_TEXT and data == b"today":
                    # Only an open island requests history. Do not add a full
                    # day's chart to every state push or to other subscribers.
                    try:
                        chart = self.api.today()
                    except sqlite3.Error:
                        log.exception("Could not read today's activity")
                        chart = None
                    send(ws.text(json.dumps({"type": "today", "data": chart}, ensure_ascii=False)))
        except (EOFError, OSError, ws.ProtocolError, ValueError):
            pass
        finally:
            closed.set()


def _static(name: str) -> bytes:
    return resources.files("attn.api").joinpath("static", name).read_bytes()


# ---------------------------------------------------------------- server

class _Httpd(ThreadingHTTPServer):
    def handle_error(self, request, client_address) -> None:
        # a client that goes away mid-request (closed tab, island restart) is normal
        log.debug("api request ended with an error", exc_info=True)


class ApiServer:
    def __init__(self, api: Api, port: int | None = None, stop: threading.Event | None = None) -> None:
        self.stop = stop or threading.Event()
        want = port_from_env() if port is None else port
        extra = tuple(o.strip() for o in os.environ.get(ENV_ORIGINS, "").split(",") if o.strip())
        self._httpd = _Httpd(("127.0.0.1", want), Handler, bind_and_activate=False)
        self._httpd.daemon_threads = True
        self._httpd.allow_reuse_address = False  # never share a port with another attnd
        self._httpd.server_bind()
        self._httpd.server_activate()
        self.port = self._httpd.server_address[1]
        origins = frozenset(BASE_ORIGINS + extra + (f"http://127.0.0.1:{self.port}",
                                                   f"http://localhost:{self.port}"))
        handler = type("BoundHandler", (Handler,), {"api": api, "port": self.port, "origins": origins,
                                                    "stop": self.stop})
        self._httpd.RequestHandlerClass = handler
        _write_info(self.port)  # the socket already listens: clients may connect from now on

    def serve(self) -> None:
        try:
            self._httpd.serve_forever(poll_interval=0.5)
        finally:
            self._httpd.server_close()
            try:
                info_path().unlink(missing_ok=True)
            except OSError:  # pragma: no cover
                pass

    def shutdown(self) -> None:
        self.stop.set()
        self._httpd.shutdown()


def _write_info(port: int) -> None:
    path = info_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"port": port, "pid": os.getpid(), "api_version": API_VERSION,
                                   "url": f"http://127.0.0.1:{port}/"}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:  # pragma: no cover
        log.warning("api.json not written: %s", type(exc).__name__)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
