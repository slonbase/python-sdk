"""Reading a stream of server-sent events. Nothing here is public."""

from __future__ import annotations

import json
import socket
from collections.abc import Mapping
from contextlib import suppress
from typing import Any
from urllib.parse import quote

import httpx

from ._encode import to_json
from ._errors import SlonbaseError

CONNECT = "PB_CONNECT"
"""The first event of a stream, which has the ``clientId``."""
OAUTH2 = "@oauth2"
"""The topic on which the server hands over the code of an OAuth2 sign-in."""
SILENCE = 90.0
"""The server writes something at least every 30 seconds: silence for longer is a dead line."""
FIRST_RETRY = 0.25
MAX_RETRY = 10.0


class EventParser:
    """Takes a stream piece by piece, and gives its events as ``(name, data)``.

    (It splits bytes at line breaks only: a text may hold other characters that
    ``str.splitlines()`` takes for one, such as U+2028.)
    """

    def __init__(self) -> None:
        self._rest: list[bytes] = []
        self._name = ""
        self._data: list[str] = []

    def feed(self, chunk: bytes) -> list[tuple[str, str]]:
        events = []
        if b"\n" not in chunk:
            # (joined once the line is whole: joining at each piece takes the square of its length)
            self._rest.append(chunk)
            return []
        *lines, rest = b"".join([*self._rest, chunk]).split(b"\n")
        self._rest = [rest]
        for raw in lines:
            line = raw.removesuffix(b"\r").decode("utf-8", "replace")
            if not line:
                if self._data:
                    events.append((self._name or "message", "\n".join(self._data)))
                self._name, self._data = "", []
                continue
            name, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if name == "event":
                self._name = value
            elif name == "data":
                self._data.append(value)
        return events


def topic_key(topic: str, query: Mapping[str, str | None]) -> str:
    """A topic with its options, as the server takes it and names its events."""
    if not topic or topic.endswith("/"):
        raise ValueError("A subscription needs a topic.")
    wanted = {name: value for name, value in query.items() if value is not None}
    if not wanted:
        return topic
    return f"{topic}?options={quote(to_json({'query': wanted}), safe='')}"


def parse_data(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def may_pass(error: SlonbaseError) -> bool:
    """Whether trying again later may help: not when the server refuses the subscription."""
    return error.status in (0, 404, 408, 429) or error.status >= 500


def interrupt(response: httpx.Response) -> None:
    """Ends a read that another thread or task is waiting in."""
    if not response.http_version.startswith("HTTP/1"):
        # (other requests share the connection; the reader sees it when the server next writes)
        return
    stream = response.extensions.get("network_stream")
    connection = stream.get_extra_info("socket") if stream is not None else None
    if connection is not None:
        with suppress(OSError):
            connection.shutdown(socket.SHUT_RDWR)
