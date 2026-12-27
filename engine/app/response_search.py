"""Find text and extract values in stored responses.

Plain text only, on purpose. The text searched comes from the target, and a
regular expression that backtracks on it would hold the interpreter, and with
it the proxy, for as long as the match takes.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from . import charset
from .content_encoding import body_prefix_for_display
from .db.store import FlowStore

#: Responses per call, so a long run is searched in steps that can be stopped.
MAX_FLOWS = 200
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_VALUE_LENGTH = 500


@dataclass(frozen=True, slots=True)
class ResponseSearch:
    """What to look for: a text to count, and the value between two others."""

    find: str = ""
    match_case: bool = False
    after: str = ""
    #: Empty means the end of the line.
    before: str = ""


def search_text(text: str, search: ResponseSearch) -> tuple[int, str | None]:
    """How often ``find`` occurs, and the first extracted value."""
    count = 0
    if search.find:
        if search.match_case:
            count = text.count(search.find)
        else:
            count = text.lower().count(search.find.lower())
    value = None
    start = text.find(search.after) if search.after else -1
    if start != -1:
        start += len(search.after)
        if search.before:
            end = text.find(search.before, start)
            value = text[start : min(end, start + MAX_VALUE_LENGTH)] if end != -1 else None
        else:
            value = text[start : start + MAX_VALUE_LENGTH].partition("\n")[0].rstrip("\r")
    return count, value


def search_responses(
    store: FlowStore, flow_ids: Sequence[str], search: ResponseSearch
) -> list[dict[str, Any]]:
    """Search the headers and decoded body of each stored response.

    ``count`` is None for a response that is no longer stored in full.
    """
    items: list[dict[str, Any]] = []
    for flow_id in flow_ids:
        # One flow at a time: a batch of large bodies would sit in memory
        # together, and hold the store's read lock while it loads.
        stored = store.get_body_chunk(flow_id, "response", offset=0, limit=MAX_BODY_BYTES)
        if stored is None or stored[3]:
            items.append({"flow_id": flow_id, "count": None, "value": None})
            continue
        raw, size, headers, _omitted = stored
        body = body_prefix_for_display(
            headers, raw, enabled=True, limit=MAX_BODY_BYTES, input_complete=size <= MAX_BODY_BYTES
        )[0]
        content_type = next(
            (value for name, value in headers if name.lower() == "content-type"), None
        )
        head = "".join(f"{name}: {value}\r\n" for name, value in headers)
        count, value = search_text(f"{head}\r\n{charset.decode_body(content_type, body)}", search)
        items.append({"flow_id": flow_id, "count": count, "value": value})
    return items
