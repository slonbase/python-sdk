from __future__ import annotations

import asyncio  # async only
import os
import threading
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import TYPE_CHECKING, Any
from weakref import WeakSet

import httpx

if TYPE_CHECKING:
    from .realtime import AsyncSubscription


class AsyncConnections:
    """The connections of a client and of those made from it with ``with_options()``.

    A forked process makes its own: two processes that read from one connection get each other's
    answers. So does another event loop, which can't use those of the first.
    """

    def __init__(self, given: httpx.AsyncClient | None) -> None:
        self._given = given
        self._closed = False
        self._loop: Any = None  # async only
        self._forget()
        _all.add(self)

    def _forget(self) -> None:
        """Leaves what belongs to another process or loop: it isn't ours to close."""
        self._lock = threading.Lock()
        self._http: httpx.AsyncClient | None = None
        self._streams: httpx.AsyncClient | None = None
        self._subscriptions: WeakSet[AsyncSubscription[Any]] = WeakSet()

    def http(self) -> httpx.AsyncClient:
        """For a request."""
        if self._given is not None:
            return self._given
        self._check()
        with self._lock:
            if self._http is None:
                self._http = _make(httpx.Limits(max_connections=100, max_keepalive_connections=20))
            return self._http

    def http_for(self, subscription: AsyncSubscription[Any]) -> httpx.AsyncClient:
        """For the stream of a subscription. These have no limit, and take no place from requests."""
        self._check()
        with self._lock:
            self._subscriptions.add(subscription)
            if self._given is not None:
                return self._given
            if self._streams is None:
                self._streams = _make(httpx.Limits(max_connections=None, max_keepalive_connections=0))
            return self._streams

    async def aclose(self) -> None:
        self._check_loop()  # async only
        with self._lock:
            subscriptions = list(self._subscriptions)
            # (before anything else, so that one that reconnects just now ends, and doesn't fail)
            for subscription in subscriptions:
                subscription._closed = True
            self._closed = self._given is None
            clients = [self._http, self._streams]
        # (each of them, also when one fails, or when whoever waits here is cancelled)
        failure: BaseException | None = None
        for one in (*subscriptions, *clients):
            try:
                if one is not None:
                    await one.aclose()
            except BaseException as error:
                failure = failure or error
        if failure is not None:
            raise failure

    def _check_loop(self) -> None:  # async only
        try:  # async only
            loop = asyncio.get_running_loop()  # async only
        except RuntimeError:  # async only
            return  # async only
        if loop is not self._loop:  # async only
            self._forget()  # async only
            self._loop = loop  # async only

    def _check(self) -> None:
        self._check_loop()  # async only
        if self._closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")


def _make(limits: httpx.Limits) -> httpx.AsyncClient:
    # (no cookies: clients of different users may share the connections, but nothing else)
    return httpx.AsyncClient(cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])), limits=limits)


_all: WeakSet[AsyncConnections] = WeakSet()


def _after_fork() -> None:
    for connections in list(_all):
        connections._forget()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
