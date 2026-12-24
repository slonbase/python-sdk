from __future__ import annotations

import inspect  # async only
import logging
import random
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping
from types import TracebackType
from typing import TYPE_CHECKING, Any, Generic, TypeVar

import httpx
from anyio import sleep

from .._errors import SlonbaseError
from .._models import Message
from .._sse import CONNECT, FIRST_RETRY, MAX_RETRY, SILENCE, EventParser, interrupt, may_pass, parse_data, topic_key

if TYPE_CHECKING:
    from .client import AsyncSlonbase

T = TypeVar("T")

logger = logging.getLogger("slonbase")


class AsyncSubscription(Generic[T]):
    """Events as they happen: loop over it, inside an ``async with`` block that ends it.

    It has a connection of its own. A lost one comes back by itself; events from the time between
    aren't sent again, so ``on_reconnect`` is where to load your data anew.
    """

    def __init__(
        self,
        client: AsyncSlonbase,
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
        self._chunks: AsyncIterator[bytes] | None = None
        self._reading = False
        self._closed = False
        # (the id the server knows the connection by: one that comes back has another)
        self._client_id = ""

    async def __aenter__(self) -> AsyncSubscription[T]:
        if self._response is None:
            await self._connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Ends the subscription. A loop over it ends too, also one in another thread or task."""
        self._closed = True
        response = self._response
        if response is None:
            return
        if self._reading:
            # (the one who reads closes it)
            interrupt(response)
        else:
            await self._disconnect()

    def __aiter__(self) -> AsyncSubscription[T]:
        return self

    async def __anext__(self) -> T:
        while not self._closed:
            if self._pending:
                return self._pending.popleft()
            try:
                if self._response is None:
                    await self._connect()
                else:
                    await self._take()
            except SlonbaseError as error:
                if self._closed:
                    break
                if self._response is None or not may_pass(error):
                    await self.aclose()
                    raise
                logger.warning("The realtime connection was lost: %s", error)
                await self._reconnect()
        await self._disconnect()
        raise StopAsyncIteration

    async def _wait_for(self, matches: Callable[[T], bool], ends: float) -> T:
        """The first event that matches, on this very connection, until a time of the monotonic
        clock. (It is looked at whenever something comes, which is every half a minute at least.)"""
        while True:
            while self._pending:
                if matches(event := self._pending.popleft()):
                    return event
            if time.monotonic() > ends:
                raise SlonbaseError("Nobody finished signing in within the time there was.")
            await self._take()

    async def _take(self) -> list[tuple[str, str]]:
        """Reads what comes next, and keeps the events of the topics."""
        assert self._chunks is not None
        self._reading = True
        try:
            chunk = await self._chunks.__anext__()
        except StopAsyncIteration:
            raise SlonbaseError("The server closed the realtime connection.") from None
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
                self._pending.append(self._convert(self._topics[name], parse_data(data)))
        return events

    async def _connect(self) -> None:
        response = await self._client._request(
            "GET",
            "/api/realtime",
            headers={"Accept": "text/event-stream", "Cache-Control": "no-store"},
            silence=SILENCE,
        )
        self._parser = EventParser()
        self._response = response
        self._chunks = response.aiter_bytes()
        try:
            first = None
            while first is None:
                first = next((data for name, data in await self._take() if name == CONNECT), None)
            self._client_id = str((parse_data(first) or {}).get("clientId") or "")
            body = {"clientId": self._client_id, "subscriptions": list(self._topics)}
            await self._client._request("POST", "/api/realtime", body=body)
        except BaseException:
            await self._disconnect()
            raise

    async def _disconnect(self) -> None:
        response, self._response, self._chunks = self._response, None, None
        if response is not None:
            await response.aclose()

    async def _reconnect(self) -> None:
        await self._disconnect()
        delay = FIRST_RETRY
        while True:
            # (spread out, so that a restarted server isn't met by all its clients at once)
            await sleep(delay * random.uniform(0.5, 1))
            if self._closed:
                return
            try:
                await self._connect()
                break
            except SlonbaseError as error:
                if not may_pass(error):
                    await self.aclose()
                    raise
            delay = min(delay * 2, MAX_RETRY)
        if self._on_reconnect and not self._closed:
            result = self._on_reconnect()
            if inspect.isawaitable(result):  # async only
                await result  # async only


class AsyncRealtimeService:
    """Several topics over one connection. For one, there are ``collection(...).subscribe()`` and
    ``topic(...).subscribe()``."""

    def __init__(self, client: AsyncSlonbase) -> None:
        self._client = client

    def subscribe(self, *topics: str, on_reconnect: Callable[[], object] | None = None) -> AsyncSubscription[Message]:
        """Listens to topics such as ``posts/*``, ``posts/RECORD_ID`` and ``custom/room-1``."""
        if not topics:
            raise ValueError("A subscription needs a topic.")
        return AsyncSubscription(self._client, {topic_key(t, {}): t for t in topics}, Message, on_reconnect)


class AsyncTopic:
    """One realtime topic of your own (``custom/<name>`` for the server)."""

    def __init__(self, client: AsyncSlonbase, name: str) -> None:
        if not re.fullmatch(r"[\w.:-]{1,100}", name, re.ASCII):
            raise ValueError("A topic's name is up to 100 letters, digits, `_`, `.`, `:` or `-`.")
        self._client = client
        self.name = name

    def subscribe(self, *, on_reconnect: Callable[[], object] | None = None) -> AsyncSubscription[Any]:
        """Receives the topic's messages: what was published, as Python values."""
        topic = f"custom/{self.name}"
        return AsyncSubscription(self._client, {topic_key(topic, {}): topic}, lambda _, data: data, on_reconnect)
