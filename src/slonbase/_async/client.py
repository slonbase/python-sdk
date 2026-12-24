from __future__ import annotations

import json
import os
import random
import stat
from collections.abc import AsyncIterable, Mapping
from contextlib import suppress
from http.cookiejar import CookieJar, DefaultCookiePolicy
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
from .._version import __version__
from .admin import AsyncAdmin
from .batch import AsyncBatch
from .realtime import AsyncRealtimeService, AsyncTopic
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
        if token and auth_store:
            raise ValueError("Give either a token or an auth_store.")
        self.base_url = base_url.rstrip("/")
        self.auth_store = auth_store or AuthStore(token)
        self.lang = lang
        self.timeout = timeout
        self.retries = retries
        self._headers = dict(headers or {})
        self._query = dict(query or {})
        self._owns_http = http_client is None
        # (no cookies: clients of different users may share the connections, but nothing else)
        self._http = http_client or httpx.AsyncClient(cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])))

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
        if self._owns_http:
            await self._http.aclose()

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
        own = self._headers
        if auth_store:
            # (it would win over the other sign-in)
            own = {name: value for name, value in own.items() if name.lower() != "authorization"}
        return AsyncSlonbase(
            self.base_url,
            auth_store=auth_store or self.auth_store,
            lang=lang or self.lang,
            timeout=self.timeout if timeout is _UNSET else timeout,
            retries=self.retries if retries is None else retries,
            headers={**own, **(headers or {})},
            query={**self._query, **(query or {})},
            http_client=self._http,
        )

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
        silence: float | None = None,
    ) -> httpx.Response:
        """
        :param slow: The server may take any time to answer.
        :param stream: Leaves the answer to be read.
        :param silence: The same, for one without an end that may be silent for so many seconds.
        """
        # (a subscription connects again by itself)
        retries = self.retries if method.upper() in ("GET", "HEAD") and silence is None else 0
        for attempt in range(retries + 1):
            try:
                return await self._request_once(
                    method,
                    path,
                    query=query,
                    body=body,
                    headers=headers,
                    read=None if slow else silence or self.timeout,
                    stream=stream or silence is not None,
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
    ) -> httpx.Response:
        url = self.build_url(path)
        search = query_string({**self._query, **(query or {})})
        if search:
            url += ("&" if "?" in url else "?") + search

        sent = httpx.Headers({"User-Agent": f"slonbase-python/{__version__}", "Accept-Language": self.lang})
        if self.auth_store.token:
            sent["Authorization"] = self.auth_store.token
        sent.update(self._headers)
        sent.update(headers)

        timeout = httpx.Timeout(self.timeout, read=read)
        content = to_body(body) if isinstance(body, Mapping) else body
        try:
            if isinstance(content, Form):
                request = self._http.build_request(
                    method, url, headers=sent, data=content.data, files=content.files, timeout=timeout
                )
            else:
                if content is not None:
                    sent.setdefault("Content-Type", "application/json")
                request = self._http.build_request(method, url, headers=sent, content=content, timeout=timeout)
            response = await self._http.send(request, stream=stream)
            if stream and not response.is_success:
                await response.aread()
        except (httpx.HTTPError, httpx.InvalidURL) as error:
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
    except ValueError:
        return None
