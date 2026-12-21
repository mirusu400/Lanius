"""Exercise the desktop shell's stop requests against an engine process.

The shell can stop after captures are saved or first finish closing SQLite.
The WAL preserves committed captures across a hard stop, while closing the
last connection normally makes the project file portable on its own.
"""

from __future__ import annotations

import contextlib
import http.client
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from websockets.sync.client import connect as connect_websocket

ENGINE_DIR = Path(__file__).resolve().parents[1]
TOKEN = "engine-stop-test-token"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _api(port: int, method: str, path: str) -> int:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        method=method,
        data=b"" if method == "POST" else None,
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.status


class _Target(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - http.server naming
        body = b"captured"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture()
def target():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Target)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


@pytest.fixture()
def engine(tmp_path):
    api_port, proxy_port = _free_port(), _free_port()
    db_path = tmp_path / "project.sqlite"
    log_path = tmp_path / "engine.log"
    env = dict(
        os.environ,
        LANIUS_DATA_DIR=str(tmp_path / "data"),
        LANIUS_MITM_CONFDIR=str(tmp_path / "mitm"),
        LANIUS_API_TOKEN=TOKEN,
    )
    with open(log_path, "w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                sys.executable, "-m", "app.main",
                "--api-port", str(api_port),
                "--proxy-port", str(proxy_port),
                "--db", str(db_path),
            ],
            cwd=ENGINE_DIR,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 60
            while True:
                with contextlib.suppress(OSError):
                    if _api(api_port, "GET", "/api/status") == 200:
                        break
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail("engine did not start:\n" + log_path.read_text("utf-8"))
                time.sleep(0.2)
            yield process, api_port, proxy_port, db_path
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(10)


def _shell_stop_request(port: int, *, finish: bool = False) -> str:
    """Send the request exactly as the desktop shell writes it.

    Mirrors ``request_engine_stop_at`` in shell/src-tauri/src/lib.rs,
    including ``Host: localhost`` without a port, which the engine's Host
    allowlist must accept. A refusal there would silently send the shell
    down its fallback stop path.
    """
    path = "/api/finish-stop" if finish else "/api/prepare-stop"
    request = (
        f"POST {path} HTTP/1.1\r\nHost: localhost\r\n"
        f"Authorization: Bearer {TOKEN}\r\nContent-Length: 0\r\n"
        "Connection: close\r\n\r\n"
    )
    with socket.create_connection(("127.0.0.1", port), timeout=0.3) as sock:
        sock.settimeout(3 if finish else 1)
        sock.sendall(request.encode())
        return sock.makefile("rb").readline().decode()


def _copy_after_kill(source: Path, destination: Path) -> None:
    # Same Windows handle delay as below: the copy can fail for a moment.
    deadline = time.monotonic() + 10
    while True:
        try:
            shutil.copyfile(source, destination)
            return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def _read_after_kill(db_path: Path) -> tuple[set[str], str]:
    # Windows releases a killed process's file handles a moment after it
    # exits (about 50 ms here); opening the WAL database sooner fails.
    deadline = time.monotonic() + 10
    while True:
        try:
            with contextlib.closing(sqlite3.connect(db_path)) as db:
                saved = {row[0] for row in db.execute("SELECT path FROM flows")}
                return saved, db.execute("PRAGMA integrity_check").fetchone()[0]
        except sqlite3.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def _capture(proxy_port: int, target: int, path: str) -> None:
    # urllib's ProxyHandler bypasses 127.0.0.1 on macOS.
    conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=10)
    try:
        conn.request("GET", f"http://127.0.0.1:{target}{path}")
        assert conn.getresponse().read() == b"captured"
    finally:
        conn.close()


def _wait_for_capture(reader: sqlite3.Connection, path: str) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        row = reader.execute("SELECT status_code FROM flows WHERE path=?", (path,)).fetchone()
        if row == (200,):
            return
        time.sleep(0.01)
    pytest.fail(f"capture did not persist: {path}")


def test_flushed_captures_survive_a_hard_kill(engine, target) -> None:
    process, api_port, proxy_port, db_path = engine
    paths = [f"/stop-test/{index}" for index in range(5)]
    for path in paths:
        _capture(proxy_port, target, path)

    assert _shell_stop_request(api_port).startswith("HTTP/1.1 200 ")
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", proxy_port), timeout=2).close()
    process.kill()
    process.wait(10)

    saved, integrity = _read_after_kill(db_path)
    assert set(paths) <= saved
    assert integrity == "ok"


def test_finish_stop_leaves_a_standalone_database_with_an_open_event_stream(engine, target) -> None:
    process, api_port, proxy_port, db_path = engine
    with connect_websocket(
        f"ws://127.0.0.1:{api_port}/ws",
        subprotocols=[f"lanius-auth-{TOKEN}"],
        proxy=None,
    ):
        _capture(proxy_port, target, "/standalone")
        assert _shell_stop_request(api_port).startswith("HTTP/1.1 200 ")
        assert _shell_stop_request(api_port, finish=True).startswith("HTTP/1.1 204 ")
        process.kill()
        process.wait(10)

    alone = db_path.with_name("alone.sqlite")
    _copy_after_kill(db_path, alone)
    assert _read_after_kill(alone) == ({"/standalone"}, "ok")


def test_finish_stop_leaves_main_file_untouched_while_another_reader_needs_wal(engine, target) -> None:
    process, api_port, proxy_port, db_path = engine
    with contextlib.closing(sqlite3.connect(db_path)) as setup:
        assert setup.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)

    # Read the main file outside our SQLite connections. Closing a raw file
    # descriptor in this process can drop SQLite's POSIX locks on that file.
    before_stop = db_path.read_bytes()
    read_only = db_path.as_uri() + "?mode=ro"
    with contextlib.closing(sqlite3.connect(read_only, uri=True)) as observer:
        _capture(proxy_port, target, "/before-reader")
        _wait_for_capture(observer, "/before-reader")
        with contextlib.closing(sqlite3.connect(read_only, uri=True)) as reader:
            reader.execute("BEGIN")
            assert reader.execute("SELECT count(*) FROM flows").fetchone() == (1,)
            _capture(proxy_port, target, "/after-reader")
            _wait_for_capture(observer, "/after-reader")

            assert _shell_stop_request(api_port).startswith("HTTP/1.1 200 ")
            assert _shell_stop_request(api_port, finish=True).startswith("HTTP/1.1 409 ")
            process.kill()
            process.wait(10)

    alone = db_path.with_name("alone.sqlite")
    _copy_after_kill(db_path, alone)
    assert alone.read_bytes() == before_stop
    assert _read_after_kill(db_path) == ({"/before-reader", "/after-reader"}, "ok")
