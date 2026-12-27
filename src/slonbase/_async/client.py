from __future__ import annotations

import json
import os
import random
import re
import stat
from collections.abc import AsyncIterable, Mapping
from contextlib import suppress
from pathlib import Path
from secrets import token_hex
from types import TracebackType
from typing import Any

import httpx
from anyio import sleep

from .._auth_store import AuthStore
from .._encode import Form, check_path, make_filter, query_string, to_body
from .._errors import SlonbaseError
from .._retry import retry_delay
from .._sse import SILENCE
from .._version import __version__
from .admin import AsyncAdmin
from .batch import AsyncBatch
from .connections import AsyncConnections
from .realtime import AsyncRealtimeService, AsyncSubscription, AsyncTopic
from .records import AsyncRecordService
from .services import (
    AsyncBackupService,
    AsyncCollectionService,
    AsyncCronService,
    AsyncFileService,
    AsyncHealthService,
    AsyncLogService,
    AsyncSettingsService,
    AsyncSQLService,
)

_UNSET: Any = object()
_HEADER_VALUE = re.compile(r"(?:[!-~]+(?:[ \t]+[!-~]+)*)?")


class AsyncSlonbase:
    """A connection to one slonbase installation or project.

    Close it with ``await sb.aclose()``, or use it in an ``async with`` block.
    """

    def __init__(
        self,
        base_url: str,
        *,
        token: str = "",
        auth_store: AuthStore | None = None,
        lang: str = "en-US",
        timeout: float | None = 30,
        retries: int = 2,
        headers: Mapping[str, str] | None = None,
        query: Mapping[str, Any] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """
        :param base_url: The server's address, such as ``https://app.example.com``.
        :param token: An API key (``sb_...``) or a token to start with.
        :param auth_store: Keeps the sign-in; give two clients the same one to share it.
        :param lang: The language of the server's messages.
        :param timeout: How many seconds to wait for the network at a time; ``None`` for ever.
        :param retries: How often to try a read again when the network fails or the server is busy
            (status 429, 502, 503 or 504). Writes and sign-ins are never sent twice.
        :param headers: Sent with every request.
        :param query: Query parameters sent with every request.
        :param http_client: Your own httpx client, for proxies and the like. You close it.
        """
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("The address must start with http:// or https://.")
        try:
            address = httpx.URL(base_url)
        except httpx.InvalidURL as error:
            raise ValueError(f"The address can't be read: {error}") from None
        if not address.host or address.userinfo or "?" in base_url or "#" in base_url:
            # (a user and password would take the place of the token)
            raise ValueError("The address must be a host and perhaps a path, without a user, `?` or `#`.")
        if token and auth_store is not None:
            raise ValueError("Give either a token or an auth_store.")
        self.base_url = base_url.rstrip("/")
        self.auth_store = AuthStore(token) if auth_store is None else auth_store
        self.lang = lang
        self.timeout = timeout
        self.retries = max(0, retries)
        self._headers = dict(headers or {})
        self._query = dict(query or {})
        self._connections = AsyncConnections(http_client)
        self._shares_connections = False

        self.realtime = AsyncRealtimeService(self)
        self.files = AsyncFileService(self)
        self.collections = AsyncCollectionService(self)
        self.settings = AsyncSettingsService(self)
        self.logs = AsyncLogService(self)
        self.backups = AsyncBackupService(self)
        self.crons = AsyncCronService(self)
        self.sql = AsyncSQLService(self)
        self.health = AsyncHealthService(self)
        self.admin = AsyncAdmin(self)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.base_url}>"

    async def __aenter__(self) -> AsyncSlonbase:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Closes the connections, and ends the subscriptions."""
        if not self._shares_connections:
            await self._connections.aclose()

    def with_options(
        self,
        *,
        headers: Mapping[str, str] | None = None,
        query: Mapping[str, Any] | None = None,
        timeout: float | None = _UNSET,
        retries: int | None = None,
        lang: str | None = None,
        auth_store: AuthStore | None = None,
    ) -> AsyncSlonbase:
        """The same client with other options, sharing its connections and, unless another is
        given, its sign-in::

            await sb.with_options(timeout=300).collection("reports").create({...})
        """
        # (a header's name is the same in any case; and one with a token would win over the other sign-in)
        replaced = {name.lower() for name in headers or {}}
        if auth_store is not None:
            replaced.add("authorization")
        own = {name: value for name, value in self._headers.items() if name.lower() not in replaced}
        client = AsyncSlonbase(
            self.base_url,
            auth_store=self.auth_store if auth_store is None else auth_store,
            lang=lang or self.lang,
            timeout=self.timeout if timeout is _UNSET else timeout,
            retries=self.retries if retries is None else retries,
            headers={**own, **(headers or {})},
            query={**self._query, **(query or {})},
        )
        client._connections = self._connections
        client._shares_connections = True
        return client

    def collection(self, id_or_name: str) -> AsyncRecordService:
        """The records of a collection, by its name or id."""
        return AsyncRecordService(self, id_or_name)

    def topic(self, name: str) -> AsyncTopic:
        """Messages on a realtime topic of your own, sent by SQL or a hook. The server's settings
        say who may receive them. Needs slonbase 2.8."""
        return AsyncTopic(self, name)

    def create_batch(self) -> AsyncBatch:
        """Several creates, updates, upserts and deletes that all apply, or none."""
        return AsyncBatch(self)

    def filter(self, raw: str, params: Mapping[str, Any] | None = None, /, **values: Any) -> str:
        """Puts values in a filter, quoted as they need to be: write ``{:name}`` for each. Use it
        for anything a user typed::

            sb.filter("title ~ {:text} && created > {:since}", text=text, since=since)

        It raises a ``ValueError`` for a text that ends with a backslash, which servers up to 2.8.3
        can't read; there, one with a backslash elsewhere finds nothing.
        """
        return make_filter(raw, {**(params or {}), **values})

    def build_url(self, path: str) -> str:
        """The full address of a path of the API. A path can't have ``.`` or ``..`` in it, which would
        lead elsewhere: that is a ``SlonbaseError`` with status 404, for every method."""
        check_path(path)
        return f"{self.base_url}/{path.lstrip('/')}"

    async def send(
        self,
        path: str,
        *,
        method: str = "GET",
        query: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """Sends a request to any path, such as a route of your own, and returns its JSON
        (``None`` when the answer is empty or isn't JSON)."""
        return _json(await self._request(method, path, query=query, body=body, headers=headers))

    async def request(
        self,
        path: str,
        *,
        method: str = "GET",
        query: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """Like :meth:`send`, for an answer that isn't JSON: returns the answer itself, with its
        ``content``, ``text`` and ``headers``."""
        return await self._request(method, path, query=query, body=body, headers=headers)

    async def _data(
        self,
        path: str,
        *,
        method: str = "GET",
        query: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | str | Form | AsyncIterable[bytes] | None = None,
        headers: Mapping[str, str] | None = None,
        slow: bool = False,
        kind: type[Any] = dict,
        has: tuple[str, ...] = (),
    ) -> Any:
        """The JSON of a method of the API. Another answer with a good status, such as the page of a
        proxy or of a wrong address, must not pass for a success.

        :param kind: What it is: a ``dict``, a ``list``, or ``object`` for anything, also nothing.
        :param has: What a ``dict`` must have.
        """
        response = await self._request(method, path, query=query, body=body, headers=headers, slow=slow)
        data = _json(response)
        unread = data is None and response.content.strip() not in (b"", b"null")
        if unread or not isinstance(data, kind) or (has and any(name not in data for name in has)):
            raise SlonbaseError(
                "The answer isn't one of slonbase's API. Is the address right?",
                status=response.status_code,
                url=str(response.request.url.copy_with(query=None)),
            )
        return data

    async def _request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | str | Form | AsyncIterable[bytes] | None = None,
        headers: Mapping[str, str] | None = None,
        slow: bool = False,
        stream: bool = False,
        subscription: AsyncSubscription[Any] | None = None,
    ) -> httpx.Response:
        """
        :param slow: The server may take any time to answer.
        :param stream: Leaves the answer to be read.
        :param subscription: The one that the answer is for: a stream without an end.
        """
        # (a subscription connects again by itself)
        retries = self.retries if method.upper() in ("GET", "HEAD") and subscription is None else 0
        for attempt in range(retries + 1):
            try:
                return await self._request_once(
                    method,
                    path,
                    query=query,
                    body=body,
                    headers=headers,
                    read=None if slow else self.timeout,
                    stream=stream,
                    subscription=subscription,
                )
            except SlonbaseError as error:
                delay = retry_delay(error, attempt)
                if attempt == retries or delay is None:
                    raise
            await sleep(delay * random.uniform(0.5, 1))
        raise AssertionError("unreachable")

    async def _request_once(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None,
        body: Mapping[str, Any] | str | Form | AsyncIterable[bytes] | None,
        headers: Mapping[str, str] | None,
        read: float | None,
        stream: bool,
        subscription: AsyncSubscription[Any] | None,
    ) -> httpx.Response:
        url = self.build_url(path)
        search = query_string({**self._query, **(query or {})})
        if search:
            url += ("&" if "?" in url else "?") + search

        sent = httpx.Headers({"User-Agent": f"slonbase-python/{__version__}"})
        token = self.auth_store.token
        for given in (
            {"Accept-Language": self.lang},
            {"Authorization": token} if token else {},
            self._headers,
            headers,
        ):
            for name, value in (given or {}).items():
                # (the errors of httpx would show the value, which may be a token)
                if isinstance(value, str) and not _HEADER_VALUE.fullmatch(value):
                    raise SlonbaseError(
                        f"The header {name!r} has a line break, a space at an end, or a character it can't have.",
                        url=url,
                    )
                sent[name] = value

        timeout = httpx.Timeout(self.timeout, read=read)
        http = self._connections.http_for(subscription) if subscription else self._connections.http()
        content = to_body(body) if isinstance(body, Mapping) else body
        try:
            if isinstance(content, Form):
                request = http.build_request(
                    method, url, headers=sent, data=content.data, files=content.files, timeout=timeout
                )
            else:
                if content is not None:
                    sent.setdefault("Content-Type", "application/json")
                request = http.build_request(method, url, headers=sent, content=content, timeout=timeout)
            # (a write that is redirected could become a read, which looks as if it had worked)
            follow = httpx.USE_CLIENT_DEFAULT if method.upper() in ("GET", "HEAD") else False
            response = await http.send(request, stream=stream or subscription is not None, follow_redirects=follow)
            if not response.is_success:
                await response.aread()
            elif subscription:
                # (httpcore looks at it anew for the content, which may be silent for longer)
                response.request.extensions["timeout"]["read"] = SILENCE
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as error:
            message = str(error) or f"The request failed: {type(error).__name__}."
            raise SlonbaseError(message, url=url) from error
        finally:
            if isinstance(content, Form):
                content.close()

        if response.is_success:
            return response
        if response.is_redirect:
            target = response.headers.get("location", "")
            raise SlonbaseError(
                f"The server redirects to {target!r}. Use its final address as the base URL.",
                status=response.status_code,
                url=url,
            )
        answer = _json(response)
        failure = SlonbaseError(
            f"The request failed with status {response.status_code}.",
            status=response.status_code,
            url=url,
            response=answer if isinstance(answer, dict) else None,
        )
        failure._retry_after = response.headers.get("retry-after", "")
        raise failure

    async def _save(self, address: str, path: str | Path, query: Mapping[str, Any], mode: int = 0o666) -> None:
        """Writes an answer to a file, which is only there once it is whole. A new file gets the
        ``mode``, less what the system's umask takes away; one that was there keeps its own."""
        # (what a link leads to is replaced, not the link; and a device or folder is left alone)
        target = Path(path).resolve()
        if target.exists() and not target.is_file():
            raise ValueError(f"{str(path)!r} isn't a file.")
        kept = stat.S_IMODE(target.stat().st_mode) if target.exists() else None
        response = await self._request("GET", address, query=query, stream=True)
        part = target.with_name(f".{token_hex(8)}.part")
        try:
            with open(
                part, "xb", opener=lambda name, flags: os.open(name, flags, mode if kept is None else 0o600)
            ) as file:
                async for chunk in response.aiter_bytes():
                    file.write(chunk)
            if kept is not None:
                part.chmod(kept)
            part.replace(target)
        except httpx.HTTPError as error:
            message = str(error) or f"The download failed: {type(error).__name__}."
            raise SlonbaseError(message, url=self.build_url(address)) from error
        finally:
            await response.aclose()
            with suppress(FileNotFoundError):
                part.unlink()


def _json(response: httpx.Response) -> Any:
    try:
        return json.loads(response.content) if response.content else None
    except (ValueError, RecursionError):
        return None
