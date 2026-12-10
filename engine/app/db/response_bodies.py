"""Shared storage for byte-identical static HTTP responses in a project."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import PurePosixPath
from urllib.parse import unquote

from ..media_storage import MEDIA_EXTENSIONS

# Below this size the reference, digest and extra indexes can cost more than
# keeping small, unique responses on the flow row.
MIN_SHARED_BODY_BYTES = 1024
_STATIC_MIMES = frozenset({
    "text/css", "text/javascript", "application/javascript", "application/x-javascript",
    "text/ecmascript", "application/ecmascript", "application/wasm", "application/pdf",
    "application/ogg", "application/font-woff", "application/font-woff2", "application/font-sfnt",
    "application/vnd.ms-fontobject",
    "application/vnd.apple.mpegurl", "application/x-mpegurl", "application/dash+xml",
    "application/manifest+json",
})
_STATIC_EXTENSIONS = MEDIA_EXTENSIONS | {
    ".js", ".mjs", ".cjs", ".css", ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".wasm", ".map", ".webmanifest", ".pdf", ".m3u8", ".mpd", ".jxl", ".heic", ".heif",
}


def is_static_response(
    flow_type: str, method: str | None, status: int | None, path: str | None,
    content_type: str | None, size: int, omitted: bool,
) -> bool:
    if (size < MIN_SHARED_BODY_BYTES or omitted or flow_type != "http"
            or method != "GET" or status not in range(200, 300)):
        return False
    mime = (content_type or "").partition(";")[0].strip().lower()
    if mime.startswith(("image/", "audio/", "video/", "font/", "application/x-font-")) or mime in _STATIC_MIMES:
        return True
    extension = PurePosixPath(unquote((path or "").split("?", 1)[0]).lower()).suffix
    if mime in {"application/json", "text/json"}:
        return extension in {".map", ".webmanifest"}
    return mime in {"", "application/octet-stream", "binary/octet-stream", "text/plain"} and extension in _STATIC_EXTENSIONS


def share_response_body(conn: sqlite3.Connection, body: bytes) -> int | None:
    digest = hashlib.sha256(body).digest()
    row = conn.execute(
        "INSERT INTO flow_response_bodies(digest, body) VALUES (?, ?)"
        " ON CONFLICT(digest) DO NOTHING RETURNING id",
        (digest, body),
    ).fetchone()
    if row is None:
        # Keep the original bytes inline if two different bodies ever have
        # the same digest. The write and flow reference share a transaction.
        row = conn.execute(
            "SELECT id FROM flow_response_bodies WHERE digest = ? AND body = ?", (digest, body)
        ).fetchone()
    return int(row[0]) if row is not None else None


def response_body_sql(template: str = "{body}", *, flow: str = "flows") -> str:
    """Apply a SQL expression to the inline or shared copy of a response."""
    inline = template.format(body=f"{flow}.response_body")
    shared = template.format(body="body")
    return f"COALESCE({inline}, (SELECT {shared} FROM flow_response_bodies WHERE id = {flow}.response_body_id))"


_DELETE_UNUSED = """DELETE FROM flow_response_bodies WHERE id = OLD.response_body_id
    AND NOT EXISTS (SELECT 1 FROM flows WHERE response_body_id = OLD.response_body_id);"""

MIGRATION = (
    """CREATE TABLE flow_response_bodies (
        id INTEGER PRIMARY KEY,
        digest BLOB NOT NULL UNIQUE,
        body BLOB NOT NULL
    )""",
    "ALTER TABLE flows ADD COLUMN response_body_id INTEGER REFERENCES flow_response_bodies(id)",
    "CREATE INDEX idx_flows_response_body_id ON flows(response_body_id) WHERE response_body_id IS NOT NULL",
    f"""CREATE TRIGGER flow_response_body_delete AFTER DELETE ON flows
        WHEN OLD.response_body_id IS NOT NULL BEGIN {_DELETE_UNUSED} END""",
    f"""CREATE TRIGGER flow_response_body_update AFTER UPDATE OF response_body_id ON flows
        WHEN OLD.response_body_id IS NOT NULL AND OLD.response_body_id IS NOT NEW.response_body_id
        BEGIN {_DELETE_UNUSED} END""",
)
