# Generated from ../_async by scripts/generate_sync.py: change that file, not this one.
from __future__ import annotations

import os
import threading
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import TYPE_CHECKING, Any
from weakref import WeakSet

import httpx

if TYPE_CHECKING:
    from .realtime import Subscription


class Connections:
    """The connections of a client and of those made from it with ``with_options()``.

    A forked process makes its own: two processes that read from one connection get each other's
    answers. So does another event loop, which can't use those of the first.
    """

    def __init__(self, given: httpx.Client | None) -> None:
        self._given = given
        self._closed = False
        self._forget()
        _all.add(self)

    def _forget(self) -> None:
        """Leaves what belongs to another process or loop: it isn't ours to close."""
        self._lock = threading.Lock()
        self._http: httpx.Client | None = None
        self._streams: httpx.Client | None = None
        self._subscriptions: WeakSet[Subscription[Any]] = WeakSet()

    def http(self) -> httpx.Client:
        """For a request."""
        if self._given is not None:
            return self._given
        self._check()
        with self._lock:
            if self._http is None:
                self._http = _make(httpx.Limits(max_connections=100, max_keepalive_connections=20))
            return self._http

    def http_for(self, subscription: Subscription[Any]) -> httpx.Client:
        """For the stream of a subscription. These have no limit, and take no place from requests."""
        self._check()
        with self._lock:
            self._subscriptions.add(subscription)
            if self._given is not None:
                return self._given
            if self._streams is None:
                self._streams = _make(httpx.Limits(max_connections=None, max_keepalive_connections=0))
            return self._streams

    def close(self) -> None:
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
                    one.close()
            except BaseException as error:
                failure = failure or error
        if failure is not None:
            raise failure


    def _check(self) -> None:
        if self._closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")


def _make(limits: httpx.Limits) -> httpx.Client:
    # (no cookies: clients of different users may share the connections, but nothing else)
    return httpx.Client(cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])), limits=limits)


_all: WeakSet[Connections] = WeakSet()


def _after_fork() -> None:
    for connections in list(_all):
        connections._forget()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
