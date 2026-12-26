"""Deleting captured requests.

The history only had "clear everything". A capture is mostly noise, and
the reason to remove some of it is disk: this database is 86MB of mostly
images. So deleting has to actually shrink the file, not just hide rows.
"""

from __future__ import annotations

import logging
import socket
import sqlite3
import threading
import time

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.config import Settings
from app.db.store import FlowRecord, FlowStore


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture()
def client(tmp_path):
    settings = Settings(
        proxy_port=free_port(),
        api_port=free_port(),
        data_dir=tmp_path,
        db_path=tmp_path / "f.sqlite",
        confdir=tmp_path / "mitm",
    )
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as c:
        seed(c)
        yield c


def add(client, **kwargs) -> None:
    base = dict(
        id=kwargs.pop("id"),
        method="GET",
        scheme="https",
        host="a.test",
        port=443,
        path="/index.html",
        started_at=time.time(),
        status_code=200,
    )
    base.update(kwargs)
    client.app.state.store.upsert(FlowRecord(**base))


def seed(client) -> None:
    add(client, id="1", path="/api/v1/users")
    add(client, id="2", path="/api/v1/login", method="POST")
    add(client, id="3", path="/api/v2/things")
    add(client, id="4", path="/static/logo.png")
    # Same prefix as a word, which a naive LIKE would swallow.
    add(client, id="5", path="/apidocs")
    add(client, id="6", host="b.test", path="/api/v1/users")
    add(client, id="7", host="a.test", port=8443, path="/api/v1/users")


def ids(client) -> set[str]:
    return {i["id"] for i in client.get("/api/flows?limit=500").json()["items"]}


class TestById:
    def test_removes_one(self, client) -> None:
        assert client.post("/api/flows/delete", json={"ids": ["1"]}).json() == {
            "deleted": 1
        }
        assert "1" not in ids(client)

    def test_removes_several_at_once(self, client) -> None:
        # A selection is several rows; one request per row would be a
        # burst of writes and a partial result if one failed.
        response = client.post("/api/flows/delete", json={"ids": ["1", "2", "3"]})
        assert response.json()["deleted"] == 3
        assert {"1", "2", "3"}.isdisjoint(ids(client))

    def test_leaves_everything_else(self, client) -> None:
        before = ids(client)
        client.post("/api/flows/delete", json={"ids": ["1"]})
        assert ids(client) == before - {"1"}

    def test_an_unknown_id_deletes_nothing(self, client) -> None:
        assert client.post("/api/flows/delete", json={"ids": ["nope"]}).json() == {
            "deleted": 0
        }

    def test_the_flow_is_really_gone(self, client) -> None:
        client.post("/api/flows/delete", json={"ids": ["1"]})
        assert client.get("/api/flows/1").status_code == 404


class TestByHost:
    def test_removes_a_whole_host(self, client) -> None:
        response = client.post("/api/flows/delete", json={"host": "b.test"})
        assert response.json()["deleted"] == 1
        assert "6" not in ids(client)

    def test_keeps_other_hosts(self, client) -> None:
        client.post("/api/flows/delete", json={"host": "b.test"})
        assert {"1", "2", "3", "4", "5", "7"} <= ids(client)

    def test_a_port_distinguishes_two_sites(self, client) -> None:
        # The site map shows a:443 and a:8443 as separate sites, so
        # deleting one must not take the other.
        client.post("/api/flows/delete", json={"host": "a.test", "port": 8443})
        assert "7" not in ids(client)
        assert "1" in ids(client)


class TestByPath:
    def test_removes_a_subtree(self, client) -> None:
        response = client.post(
            "/api/flows/delete",
            json={"host": "a.test", "port": 443, "path_prefix": "/api/v1"},
        )
        assert response.json()["deleted"] == 2
        assert {"1", "2"}.isdisjoint(ids(client))

    def test_a_subtree_without_a_port_spans_both_sites(self, client) -> None:
        # a.test:443 and a.test:8443 are two sites in the map, so the UI
        # sends the port; without one the host is taken as a whole.
        response = client.post(
            "/api/flows/delete", json={"host": "a.test", "path_prefix": "/api/v1"}
        )
        assert response.json()["deleted"] == 3
        assert "7" not in ids(client)

    def test_keeps_a_sibling_branch(self, client) -> None:
        client.post(
            "/api/flows/delete", json={"host": "a.test", "path_prefix": "/api/v1"}
        )
        assert "3" in ids(client)

    def test_does_not_take_a_path_that_merely_starts_the_same(self, client) -> None:
        # "/api" is a folder, so it covers "/api/v1/users" but not
        # "/apidocs", which is a different page entirely.
        client.post("/api/flows/delete", json={"host": "a.test", "path_prefix": "/api"})
        assert "5" in ids(client)
        assert {"1", "2", "3"}.isdisjoint(ids(client))

    def test_takes_the_folder_itself(self, client) -> None:
        add(client, id="8", path="/api")
        client.post("/api/flows/delete", json={"host": "a.test", "path_prefix": "/api"})
        assert "8" not in ids(client)

    def test_a_path_is_scoped_to_its_host(self, client) -> None:
        client.post(
            "/api/flows/delete", json={"host": "a.test", "path_prefix": "/api/v1"}
        )
        assert "6" in ids(client)

    def test_a_wildcard_in_a_captured_path_is_literal(self, client) -> None:
        # LIKE reads _ and % as wildcards. A path containing one must not
        # start matching its neighbours.
        add(client, id="9", path="/a_b/x")
        add(client, id="10", path="/axb/y")
        client.post("/api/flows/delete", json={"host": "a.test", "path_prefix": "/a_b"})
        assert "9" not in ids(client)
        assert "10" in ids(client)


class TestMixedSelection:
    def test_deletes_overlapping_rows_and_folders_once(self, client) -> None:
        response = client.post(
            "/api/flows/delete",
            json={
                "ids": ["1", "4"],
                "subtrees": [
                    {
                        "host": "a.test",
                        "port": 443,
                        "scheme": "https",
                        "path_prefix": "/api/v1",
                    },
                    {"host": "b.test", "port": 443, "scheme": "https"},
                ],
            },
        )
        assert response.json() == {"deleted": 4}
        assert ids(client) == {"3", "5", "7"}

    def test_invalid_subtree_prevents_the_whole_deletion(self, client) -> None:
        response = client.post(
            "/api/flows/delete",
            json={"ids": ["1"], "subtrees": [{"host": ""}]},
        )
        assert response.status_code == 422
        assert "1" in ids(client)

    def test_large_id_selection_uses_batches(self, client) -> None:
        for number in range(500, 1002):
            add(client, id=str(number))
        selected = [str(number) for number in range(500, 1002)]
        response = client.post("/api/flows/delete", json={"ids": selected})
        assert response.json() == {"deleted": len(selected)}
        assert "1" in ids(client)

    def test_null_port_site_does_not_delete_other_ports(self, client) -> None:
        add(client, id="null-port", port=None, path="/api/v1/users")
        response = client.post(
            "/api/flows/delete",
            json={
                "subtrees": [
                    {"host": "a.test", "scheme": "https", "port_is_null": True}
                ]
            },
        )
        assert response.json() == {"deleted": 1}
        assert "null-port" not in ids(client)
        assert {"1", "7"} <= ids(client)


class TestRefusals:
    def test_an_empty_body_is_refused(self, client) -> None:
        # Otherwise an empty filter reads as "match everything", and a UI
        # bug would silently wipe the capture.
        assert client.post("/api/flows/delete", json={}).status_code == 400

    def test_and_nothing_is_deleted(self, client) -> None:
        before = ids(client)
        client.post("/api/flows/delete", json={})
        assert ids(client) == before

    def test_the_store_refuses_an_empty_prefix_too(self, tmp_path) -> None:
        # The guard belongs in the store as well: it is reachable from
        # plugins and the MCP server, not only from this endpoint.
        store = FlowStore(tmp_path / "s.sqlite")
        store.upsert(
            FlowRecord(id="x", method="GET", host="a.test", started_at=time.time())
        )
        assert store.delete_by_prefix() == 0
        assert store.get("x") is not None


class TestDiskSpace:
    def test_the_file_shrinks(self, tmp_path) -> None:
        """The point of deleting. sqlite keeps freed pages for reuse, so
        without a vacuum the file stays exactly as large and nothing is
        actually saved."""
        db = tmp_path / "big.sqlite"
        store = FlowStore(db)
        blob = b"x" * 200_000
        for i in range(40):
            store.upsert(
                FlowRecord(
                    id=str(i),
                    method="GET",
                    host="a.test",
                    path=f"/f{i}.png",
                    started_at=time.time(),
                    response_body=blob,
                )
            )
        before = db.stat().st_size
        assert before > 4_000_000

        store.delete([str(i) for i in range(40)])
        store.reclaim_space()
        after = db.stat().st_size
        assert after < before / 4


class TestSpaceNotReclaimed:
    """Deleting commits before the space is reclaimed. When the vacuum
    cannot run, the rows are gone all the same, and the answer and the
    events must say so rather than report a failure.

    Only a project from before incremental vacuum still runs the full
    vacuum on delete, so these use one."""

    @pytest.fixture()
    def client(self, tmp_path):
        legacy = sqlite3.connect(tmp_path / "f.sqlite")
        legacy.execute("PRAGMA journal_mode=WAL")
        legacy.close()
        settings = Settings(
            proxy_port=free_port(),
            api_port=free_port(),
            data_dir=tmp_path,
            db_path=tmp_path / "f.sqlite",
            confdir=tmp_path / "mitm",
        )
        with TestClient(create_app(settings), base_url="http://127.0.0.1") as c:
            assert c.app.state.store._conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 0
            seed(c)
            yield c

    @pytest.fixture(autouse=True)
    def reclaim_must_fail(self, caplog):
        # Each case must really take the failed-reclaim path, not pass
        # because the vacuum happened to succeed.
        with caplog.at_level(logging.WARNING, logger="app.api.server"):
            yield
        assert any(
            "could not reclaim their space" in record.getMessage()
            for record in caplog.get_records("call")
        )

    @pytest.fixture()
    def published(self, client, monkeypatch) -> list[str]:
        events: list[str] = []
        broker = client.app.state.broker
        original = broker.publish

        def record(kind, data):
            events.append(kind)
            return original(kind, data)

        monkeypatch.setattr(broker, "publish", record)
        return events

    @pytest.fixture()
    def no_disk_space(self, client, monkeypatch) -> None:
        store = client.app.state.store
        original = store._vacuum_space

        def nearly_full(conn):
            live, _ = original(conn)
            return live, 0

        monkeypatch.setattr(store, "_vacuum_space", nearly_full)

    def test_a_delete_on_a_nearly_full_disk(self, client, published, no_disk_space) -> None:
        response = client.post("/api/flows/delete", json={"ids": ["1"]})
        assert response.status_code == 200
        assert response.json() == {"deleted": 1}
        assert "1" not in ids(client)
        assert "flows.deleted" in published

    def test_a_delete_while_a_reader_holds_the_log(self, client, published) -> None:
        store = client.app.state.store
        # Give up on the reader quickly rather than after the default 5 s.
        store._conn.execute("PRAGMA busy_timeout = 100")
        reader = sqlite3.connect(store.path)
        try:
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM flows").fetchone()
            response = client.post("/api/flows/delete", json={"host": "b.test"})
        finally:
            reader.close()
        assert response.status_code == 200
        assert response.json() == {"deleted": 1}
        assert "6" not in ids(client)
        assert "flows.deleted" in published

    def test_clearing_on_a_nearly_full_disk(self, client, published, no_disk_space) -> None:
        response = client.delete("/api/flows")
        assert response.status_code == 200
        assert ids(client) == set()
        assert "flows.cleared" in published


def _big_project(store: FlowStore, count: int = 40) -> None:
    blob = b"x" * 200_000
    for i in range(count):
        store.upsert(
            FlowRecord(
                id=str(i),
                method="GET",
                host="a.test",
                path=f"/f{i}.png",
                started_at=time.time(),
                response_body=blob,
            )
        )


class TestIncrementalRelease:
    """A delete hands its pages back in short steps instead of rebuilding
    the whole database under the write lock, which stopped capture for
    over a minute on a large project."""

    def test_a_new_project_uses_incremental_vacuum(self, tmp_path) -> None:
        store = FlowStore(tmp_path / "new.sqlite")
        assert store._conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        store.close()

    def test_a_delete_still_shrinks_the_file(self, tmp_path) -> None:
        db = tmp_path / "big.sqlite"
        store = FlowStore(db)
        _big_project(store)
        before = db.stat().st_size
        store.delete([str(i) for i in range(40)])
        store.release_deleted_space()
        assert db.stat().st_size < before / 4
        assert store._conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
        store.close()

    def test_the_pages_go_back_in_short_steps(self, tmp_path, monkeypatch) -> None:
        store = FlowStore(tmp_path / "big.sqlite")
        _big_project(store)
        store.delete([str(i) for i in range(40)])
        monkeypatch.setattr(FlowStore, "RELEASE_PAGES_PER_STEP", 64)
        free = store._conn.execute("PRAGMA freelist_count").fetchone()[0]
        statements: list[str] = []
        store._conn.set_trace_callback(statements.append)
        store.release_deleted_space()
        store._conn.set_trace_callback(None)
        steps = [s for s in statements if "incremental_vacuum" in s]
        assert len(steps) == -(-free // 64) > 1
        assert not any(s.strip().upper() == "VACUUM" for s in statements)
        store.close()

    def test_a_reader_does_not_hold_up_the_delete(self, tmp_path) -> None:
        db = tmp_path / "big.sqlite"
        store = FlowStore(db)
        _big_project(store)
        before = db.stat().st_size
        store.delete([str(i) for i in range(40)])
        reader = sqlite3.connect(db)
        try:
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM flows").fetchone()
            started = time.monotonic()
            store.release_deleted_space()
            # Waiting on the reader would take the 5 s busy timeout.
            assert time.monotonic() - started < 3.0
        finally:
            reader.close()
        # The file is cut once a checkpoint can copy everything back.
        store._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        assert db.stat().st_size < before / 4
        store.close()

    def test_capture_writes_get_in_between_steps(self, tmp_path, monkeypatch) -> None:
        store = FlowStore(tmp_path / "big.sqlite")
        _big_project(store)
        store.delete([str(i) for i in range(40)])
        # Enough steps that the loop runs well past a few capture writes.
        monkeypatch.setattr(FlowStore, "RELEASE_PAGES_PER_STEP", 64)
        stepping = threading.Event()
        store._conn.set_trace_callback(
            lambda sql: "incremental_vacuum" in sql and stepping.set()
        )
        release = threading.Thread(target=store.release_deleted_space)
        release.start()
        try:
            assert stepping.wait(10)
            # The lock is not fair, so one write can get in by luck. Several
            # in a row only get in if the loop lets go between steps.
            for i in range(5):
                store.upsert(
                    FlowRecord(
                        id=f"live{i}", method="GET", host="b.test", path="/",
                        started_at=time.time(),
                    )
                )
            assert release.is_alive(), "the writes waited for the whole release"
        finally:
            release.join(60)
            store._conn.set_trace_callback(None)
        assert all(store.get(f"live{i}") is not None for i in range(5))
        store.close()

    def test_the_log_is_cut_afterwards(self, tmp_path) -> None:
        db = tmp_path / "big.sqlite"
        store = FlowStore(db)
        _big_project(store)
        store.delete([str(i) for i in range(40)])
        store.release_deleted_space()
        wal = Path(f"{db}-wal")
        assert not wal.exists() or wal.stat().st_size == 0
        store.close()

    def test_the_log_is_cut_once_a_reader_leaves(self, tmp_path) -> None:
        db = tmp_path / "big.sqlite"
        store = FlowStore(db)
        _big_project(store)
        store.delete([str(i) for i in range(40)])
        reader = sqlite3.connect(db)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM flows").fetchone()
        tries: list[str] = []

        def leave_on_second_try(sql: str) -> None:
            if "wal_checkpoint(TRUNCATE)" in sql:
                tries.append(sql)
                if len(tries) == 2:
                    reader.close()

        store._conn.set_trace_callback(leave_on_second_try)
        try:
            store.release_deleted_space()
        finally:
            store._conn.set_trace_callback(None)
            reader.close()
        assert len(tries) == 2
        wal = Path(f"{db}-wal")
        assert not wal.exists() or wal.stat().st_size == 0
        store.close()

    def test_an_older_project_is_converted_by_its_first_delete(self, tmp_path) -> None:
        db = tmp_path / "old.sqlite"
        legacy = sqlite3.connect(db)
        legacy.execute("PRAGMA journal_mode=WAL")
        legacy.close()
        store = FlowStore(db)
        _big_project(store)
        assert store._conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 0
        store._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        before = db.stat().st_size
        store.delete(["0"])
        store.release_deleted_space()
        assert store._conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        assert db.stat().st_size < before
        store.close()

    def test_compact_converts_an_older_project(self, tmp_path) -> None:
        db = tmp_path / "old.sqlite"
        legacy = sqlite3.connect(db)
        legacy.execute("PRAGMA journal_mode=WAL")
        legacy.close()
        store = FlowStore(db)
        _big_project(store, 4)
        store.reclaim_space()
        assert store._conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        store.close()

    def test_an_in_memory_project(self) -> None:
        store = FlowStore()
        _big_project(store, 4)
        store.delete(["0", "1"])
        store.release_deleted_space()
        assert store.get("2") is not None
        store.close()

    def test_through_the_api(self, client) -> None:
        store = client.app.state.store
        _big_project(store)
        db = Path(store.path)
        before = db.stat().st_size
        response = client.post("/api/flows/delete", json={"host": "a.test"})
        assert response.status_code == 200
        assert db.stat().st_size < before / 4

    def test_a_failed_release_still_answers(self, client, monkeypatch, caplog) -> None:
        store = client.app.state.store
        _big_project(store, 2)

        def locked() -> None:
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(store, "release_deleted_space", locked)
        with caplog.at_level(logging.WARNING, logger="app.api.server"):
            response = client.post("/api/flows/delete", json={"ids": ["0"]})
        assert response.status_code == 200
        assert response.json() == {"deleted": 1}
        assert store.get("0") is None
        assert "could not reclaim" in caplog.text


class TestReleaseAfterClear:
    """Clear leaves little behind, so rebuilding the file beats handing back
    every free page in steps, which took minutes on a large project."""

    def _statements(self, store: FlowStore) -> list[str]:
        statements: list[str] = []
        store._conn.set_trace_callback(statements.append)
        try:
            store.release_cleared_space()
        finally:
            store._conn.set_trace_callback(None)
        return statements

    def test_a_cleared_project_is_rebuilt(self, tmp_path) -> None:
        db = tmp_path / "big.sqlite"
        store = FlowStore(db)
        _big_project(store)
        before = db.stat().st_size
        store.clear()
        store.upsert(FlowRecord(id="new", method="GET", host="b.test", path="/", started_at=1))
        statements = self._statements(store)
        assert "VACUUM" in statements
        assert not any("incremental_vacuum" in sql for sql in statements)
        assert db.stat().st_size < before / 4
        assert store._conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        assert [item["id"] for item in store.page_summaries(search="b.test")["items"]] == ["new"]
        store.close()

    def test_a_project_with_much_other_data_is_released_in_steps(self, tmp_path, monkeypatch) -> None:
        db = tmp_path / "big.sqlite"
        store = FlowStore(db)
        _big_project(store)
        before = db.stat().st_size
        store.clear()
        monkeypatch.setattr(FlowStore, "REBUILD_MAX_LIVE_BYTES", 0)
        statements = self._statements(store)
        assert "VACUUM" not in statements
        assert db.stat().st_size < before / 4
        store.close()

    @pytest.mark.parametrize("log_merged", [False, True])
    def test_a_reader_does_not_hold_up_the_clear(self, tmp_path, log_merged) -> None:
        db = tmp_path / "big.sqlite"
        store = FlowStore(db)
        _big_project(store)
        before = db.stat().st_size
        store._conn.execute("PRAGMA wal_autocheckpoint = 0")
        store.clear()
        if log_merged:
            # A reader that starts now does not use the log, so cutting the
            # log still works and only the rebuild itself meets the reader.
            store._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        reader = sqlite3.connect(db)
        try:
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM flows").fetchone()
            started = time.monotonic()
            store.release_cleared_space()
            # Waiting on the reader would take the 5 s busy timeout.
            assert time.monotonic() - started < 3.0
        finally:
            reader.close()
        assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        # The file is cut once a checkpoint can copy everything back.
        store._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        assert db.stat().st_size < before / 4
        store.close()

    def test_a_failed_rebuild_falls_back_to_steps(self, tmp_path, monkeypatch) -> None:
        db = tmp_path / "big.sqlite"
        store = FlowStore(db)
        _big_project(store)
        before = db.stat().st_size
        store.clear()

        def no_space() -> None:
            raise OSError("too little free disk")

        monkeypatch.setattr(store, "reclaim_space", no_space)
        store.release_cleared_space()
        assert db.stat().st_size < before / 4
        store.close()

    def test_through_the_api(self, client) -> None:
        store = client.app.state.store
        _big_project(store)
        db = Path(store.path)
        before = db.stat().st_size
        assert client.delete("/api/flows").json() == {"ok": True}
        assert store.count() == 0
        assert db.stat().st_size < before / 4
