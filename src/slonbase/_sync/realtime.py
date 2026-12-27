# Generated from ../_async by scripts/generate_sync.py: change that file, not this one.
from __future__ import annotations

import logging
import math
import random
import re
import time
from collections import deque
from collections.abc import Iterator, Callable, Mapping
from types import TracebackType
from typing import TYPE_CHECKING, Any, Generic, TypeVar

import httpx
from time import sleep

from .._errors import SlonbaseError
from .._models import Message
from .._retry import seconds
from .._sse import CONNECT, FIRST_RETRY, MAX_RETRY, SILENCE, EventParser, interrupt, may_pass, parse_data, topic_key

if TYPE_CHECKING:
    from .client import Slonbase

T = TypeVar("T")

logger = logging.getLogger("slonbase")

_OWN = "`on_reconnect` can't read from its own subscription."


class Subscription(Generic[T]):
    """Events as they happen: loop over it, inside an ``with`` block that ends it.

    It has a connection of its own. A lost one comes back by itself; events from the time between
    aren't sent again, so ``on_reconnect`` is where to load your data anew.
    """

    def __init__(
        self,
        client: Slonbase,
        topics: Mapping[str, str],
        convert: Callable[[str, Any], T],
        on_reconnect: Callable[[], object] | None,
    ) -> None:
        self._client = client
        self._topics = topics
        self._convert = convert
        self._on_reconnect = on_reconnect
        self._pending: deque[T] = deque()
        self._parser = EventParser()
        self._response: httpx.Response | None = None
        self._chunks: Iterator[bytes] | None = None
        self._reading = False
        self._closed = False
        # (whether a connection was lost, and is not back yet or not yet told of)
        self._lost = False
        self._delay = FIRST_RETRY
        self._since = 0.0
        self._asked = 0.0
        self._telling = False
        # (the id the server knows the connection by: one that comes back has another)
        self._client_id = ""

    def __enter__(self) -> Subscription[T]:
        if self._client_id and self._closed:
            raise SlonbaseError("This subscription has ended: make a new one.")
        try:
            if self._response is None and not self._closed:
                self._connect()
        except (SlonbaseError, RuntimeError):
            # (closed by another thread or task, the loop over it just ends)
            if not self._closed:
                raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Ends the subscription. A loop over it ends too, also one in another thread or task."""
        self._closed = True
        self._end()

    def _end(self) -> None:
        self._closed = True
        response = self._response
        if response is None:
            return
        if self._reading:
            # (the one who reads closes it)
            interrupt(response)
        else:
            self._disconnect()

    def __iter__(self) -> Subscription[T]:
        return self

    def __next__(self) -> T:
        while not self._closed:
            if self._pending and not self._lost:
                return self._pending.popleft()
            self._step()
        self._disconnect()
        raise StopIteration

    def _step(self) -> None:
        # (in a task of its own: whoever waits may be cancelled, as by `asyncio.wait_for()`, which
        # would end the connection. It goes on, and what came is there when they ask again.)
        if self._telling:
            raise RuntimeError(_OWN)
        self._advance()

    def _advance(self) -> None:
        """Reads once, or connects."""
        try:
            if self._lost:
                self._reconnect()
            elif self._response is None:
                self._connect()
            else:
                self._take()
        except SlonbaseError as error:
            if self._closed:
                return
            if self._lost or self._response is None or not may_pass(error):
                self._end()
                raise
            logger.warning("The realtime connection was lost: %s", error)
            self._lost = True
            self._disconnect()
            return
        except RuntimeError:
            # (the client was closed)
            if not self._closed:
                raise
        if self._lost and not self._closed:
            self._tell()

    def _tell(self) -> None:
        """Says that the connection is back."""
        self._telling = True
        try:
            if self._on_reconnect:
                result = self._on_reconnect()
        finally:
            self._lost = self._telling = False

    def _wait_for(self, matches: Callable[[T], bool], ends: float) -> T:
        """The first event that matches, on this very connection, until a time of the monotonic
        clock. (It is looked at whenever something comes, which is every half a minute at least.)"""
        while True:
            while self._pending:
                if matches(event := self._pending.popleft()):
                    return event
            if time.monotonic() > ends:
                raise SlonbaseError("Nobody finished signing in within the time there was.")
            self._take()

    def _take(self) -> list[tuple[str, str]]:
        """Reads what comes next, and keeps the events of the topics."""
        self._reading = True
        try:
            # (looked at after `_reading` is set, as `close()` does it the other way round)
            chunks = self._chunks
            if self._closed or chunks is None:
                raise SlonbaseError("The subscription was closed.")
            chunk = chunks.__next__()
        except StopIteration:
            raise SlonbaseError("The server closed the realtime connection.") from None
        except SlonbaseError:
            raise
        except Exception as error:
            # (closing it while it is read may raise anything)
            if not self._closed and not isinstance(error, httpx.HTTPError):
                raise
            raise SlonbaseError(str(error) or f"The realtime connection failed: {type(error).__name__}.") from error
        finally:
            self._reading = False
        events = self._parser.feed(chunk)
        for name, data in events:
            if name in self._topics:
                try:
                    self._pending.append(self._convert(self._topics[name], parse_data(data)))
                except (AttributeError, KeyError, TypeError, ValueError) as error:
                    raise SlonbaseError("The server sent an event that can't be read.") from error
        return events

    def _connect(self) -> None:
        response = self._client._request(
            "GET",
            "/api/realtime",
            headers={"Accept": "text/event-stream", "Cache-Control": "no-store"},
            subscription=self,
        )
        self._parser = EventParser()
        self._response = response
        self._chunks = response.iter_bytes()
        try:
            first = None
            while first is None:
                first = next((data for name, data in self._take() if name == CONNECT), None)
            data = parse_data(first)
            self._client_id = str(data.get("clientId") or "") if isinstance(data, dict) else ""
            if not self._client_id:
                raise SlonbaseError("The server opened no realtime connection.")
            body = {"clientId": self._client_id, "subscriptions": list(self._topics)}
            self._client._request("POST", "/api/realtime", body=body)
            self._since = time.monotonic()
        except BaseException:
            self._disconnect()
            raise

    def _disconnect(self) -> None:
        response, self._response, self._chunks = self._response, None, None
        if response is not None:
            response.close()

    def _reconnect(self) -> None:
        if self._response is None and time.monotonic() - self._since > MAX_RETRY:
            self._delay = FIRST_RETRY
        while self._response is None:
            # (spread out, so that a restarted server isn't met by all its clients at once)
            delay, self._delay = self._delay * random.uniform(0.5, 1), min(self._delay * 2, MAX_RETRY)
            self._pause(max(delay, self._asked))
            if self._closed:
                return
            try:
                self._connect()
                self._asked = 0.0
            except SlonbaseError as error:
                if self._closed:
                    return
                if not may_pass(error):
                    raise
                self._asked = min(seconds(error._retry_after), SILENCE)

    def _pause(self, delay: float) -> None:
        """Waits, but not for long once it is closed."""
        steps = math.ceil(delay / 0.25)
        for _ in range(steps):
            if self._closed:
                return
            sleep(delay / steps)


class RealtimeService:
    """Several topics over one connection. For one, there are ``collection(...).subscribe()`` and
    ``topic(...).subscribe()``."""

    def __init__(self, client: Slonbase) -> None:
        self._client = client

    def subscribe(self, *topics: str, on_reconnect: Callable[[], object] | None = None) -> Subscription[Message]:
        """Listens to topics such as ``posts/*``, ``posts/RECORD_ID`` and ``custom/room-1``."""
        if not topics:
            raise ValueError("A subscription needs a topic.")
        return Subscription(self._client, {topic_key(t, {}): t for t in topics}, Message, on_reconnect)


class Topic:
    """One realtime topic of your own (``custom/<name>`` for the server)."""

    def __init__(self, client: Slonbase, name: str) -> None:
        if not re.fullmatch(r"[\w.:-]{1,100}", name, re.ASCII):
            raise ValueError("A topic's name is up to 100 letters, digits, `_`, `.`, `:` or `-`.")
        self._client = client
        self.name = name

    def subscribe(self, *, on_reconnect: Callable[[], object] | None = None) -> Subscription[Any]:
        """Receives the topic's messages: what was published, as Python values."""
        topic = f"custom/{self.name}"
        return Subscription(self._client, {topic_key(topic, {}): topic}, lambda _, data: data, on_reconnect)




