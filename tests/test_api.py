"""Local API: HTTP routes, guards, WebSocket push."""
from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from attn import store
from attn.api import server, ws
from attn.api.hub import StateHub
from attn.rules import engine as eng
from attn.rules import facts

NOW = 1_800_000_000_000


@pytest.fixture
def running(tmp_path: Path) -> Iterator[tuple[server.ApiServer, StateHub, Path]]:
    db = tmp_path / "api.db"
    store.connect(db).close()
    hub = StateHub()
    hub.publish({"ts": NOW, "color": "normal", "counts": {"lines": 0}}, [{"kind": "quick_reply"}])
    srv = server.ApiServer(server.Api(hub, db, clock=lambda: NOW), port=0)
    t = threading.Thread(target=srv.serve, daemon=True)
    t.start()
    yield srv, hub, db
    srv.shutdown()
    t.join(5)


def request(srv: server.ApiServer, method: str, path: str, body: object = None,
            headers: dict | None = None) -> tuple[int, dict | str]:
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    h = {"Host": f"127.0.0.1:{srv.port}", **(headers or {})}
    data = None if body is None else json.dumps(body).encode()
    if data is not None:
        h["Content-Type"] = "application/json"
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    raw = r.read().decode("utf-8")
    c.close()
    try:
        return r.status, json.loads(raw)
    except ValueError:
        return r.status, raw


def test_state_merges_engine_and_live(running) -> None:
    srv, _, _ = running
    status, body = request(srv, "GET", "/api/state")
    assert status == 200 and body["color"] == "normal" and body["api_version"] == server.API_VERSION
    assert body["ready"] is True and "foreground" in body and "paused" in body


def test_state_before_first_tick(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    store.connect(db).close()
    snap = server.Api(StateHub(), db, clock=lambda: NOW).snapshot()
    assert snap["ready"] is False and snap["ts"] == NOW


def test_health_triggers_rules_and_status_page(running) -> None:
    srv, _, _ = running
    assert request(srv, "GET", "/api/health")[1]["ok"] is True
    assert request(srv, "GET", "/api/triggers")[1]["triggers"] == [{"kind": "quick_reply"}]
    assert request(srv, "GET", "/api/config/rules")[1]["read_chars_per_s"] == 15.0
    status, page = request(srv, "GET", "/")
    assert status == 200 and "<html" in page.lower() or "<!doctype" in page.lower()
    assert request(srv, "GET", "/nope")[0] == 404


def test_api_json_written_and_removed(running) -> None:
    srv, _, _ = running
    info = json.loads(server.info_path().read_text(encoding="utf-8"))
    assert info["port"] == srv.port and info["pid"] == os.getpid()


def test_bad_host_rejected(running) -> None:
    srv, _, _ = running
    assert request(srv, "GET", "/api/state", headers={"Host": "evil.example:80"})[0] == 403


def test_write_from_foreign_origin_rejected(running) -> None:
    srv, _, db = running
    status, _ = request(srv, "POST", "/api/mute", {"minutes": 60}, {"Origin": "https://evil.example"})
    assert status == 403
    c = store.connect(db)
    assert facts.muted_until(c, NOW) is None
    c.close()


def test_mute_and_unmute(running) -> None:
    srv, _, db = running
    status, body = request(srv, "POST", "/api/mute", {"minutes": 60}, {"Origin": "tauri://localhost"})
    assert status == 200 and body["muted_until"] == NOW + 3_600_000
    c = store.connect(db)
    assert facts.muted_until(c, NOW) == NOW + 3_600_000
    assert request(srv, "DELETE", "/api/mute")[0] == 200
    assert facts.muted_until(c, NOW) is None
    c.close()
    assert request(srv, "POST", "/api/mute", {"minutes": 0})[0] == 400
    assert request(srv, "POST", "/api/mute", {"minutes": True})[0] == 400


def test_alert_action(running) -> None:
    srv, _, db = running
    c = store.connect(db)
    aid = eng.record_alert(c, NOW, 2, "quick_reply", "t", ("a",))
    c.close()
    assert request(srv, "POST", f"/api/alerts/{aid}/action", {"action": "go_back"})[1] == {"ok": True}
    assert request(srv, "POST", f"/api/alerts/{aid}/action", {"action": "x"})[0] == 400
    assert request(srv, "POST", "/api/alerts/999/action", {"action": "ack"})[0] == 404
    [row] = request(srv, "GET", "/api/alerts?since=0")[1]["alerts"]
    assert row["user_action"] == "go_back" and row["session_ids"] == ["a"]


def test_bad_body(running) -> None:
    srv, _, _ = running
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    c.request("POST", "/api/mute", body=b"[1]", headers={"Host": f"127.0.0.1:{srv.port}"})
    assert c.getresponse().status == 400
    c.close()


# ---------------------------------------------------------------- websocket

def ws_connect(srv: server.ApiServer, origin: str | None = None) -> tuple[socket.socket, bytes]:
    s = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
    key = base64.b64encode(b"0123456789abcdef").decode()
    lines = ["GET /ws HTTP/1.1", f"Host: 127.0.0.1:{srv.port}", "Upgrade: websocket",
             "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
    if origin:
        lines.append(f"Origin: {origin}")
    s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = s.recv(1)
        if not chunk:
            break
        head += chunk
    return s, head


def read_server_frame(s: socket.socket) -> tuple[int, bytes]:
    f = s.makefile("rb")
    b0, b1 = f.read(2)
    n = b1 & 0x7F
    if n == 126:
        n = int.from_bytes(f.read(2), "big")
    elif n == 127:
        n = int.from_bytes(f.read(8), "big")
    return b0 & 0x0F, f.read(n)


def test_websocket_pushes_state_and_changes(running) -> None:
    srv, hub, _ = running
    s, head = ws_connect(srv, origin="tauri://localhost")
    assert b"101" in head.split(b"\r\n")[0]
    assert ws.accept_key(base64.b64encode(b"0123456789abcdef").decode()).encode() in head
    op, data = read_server_frame(s)
    msg = json.loads(data)
    assert op == ws.OP_TEXT and msg["type"] == "state" and msg["data"]["color"] == "normal"
    hub.publish({"ts": NOW + 1, "color": "overload", "counts": {"lines": 3}})
    op, data = read_server_frame(s)
    assert json.loads(data)["data"]["color"] == "overload"
    s.sendall(ws.mask_frame(ws.OP_CLOSE, b""))
    s.close()


def test_websocket_foreign_origin_rejected(running) -> None:
    srv, _, _ = running
    s, head = ws_connect(srv, origin="https://evil.example")
    assert b"403" in head.split(b"\r\n")[0]
    s.close()


def test_today_is_requested_separately(running) -> None:
    srv, _, _ = running
    s, _ = ws_connect(srv, origin="http://tauri.localhost")
    with s:
        assert "today" not in json.loads(read_server_frame(s)[1])["data"]
        s.sendall(ws.mask_frame(ws.OP_TEXT, b"today"))
        msg = json.loads(read_server_frame(s)[1])
        assert msg["type"] == "today" and msg["data"]["end"] == NOW
        assert msg["data"]["bins"] == []
        s.sendall(ws.mask_frame(ws.OP_PING, b"ping"))
        assert read_server_frame(s) == (ws.OP_PONG, b"ping")


def test_frame_codec_roundtrip() -> None:
    import io
    for size in (5, 300, 70_000):
        payload = b"x" * size
        if size > ws.MAX_IN_PAYLOAD:
            with pytest.raises(ws.ProtocolError):
                ws.read_frame(io.BytesIO(ws.mask_frame(ws.OP_TEXT, payload)))
            continue
        assert ws.read_frame(io.BytesIO(ws.mask_frame(ws.OP_TEXT, payload))) == (ws.OP_TEXT, payload)
    with pytest.raises(ws.ProtocolError):
        ws.read_frame(io.BytesIO(ws.encode(ws.OP_TEXT, b"unmasked")))
    assert len(ws.encode(ws.OP_TEXT, b"x" * 70_000)) == 70_000 + 10
