from __future__ import annotations

import json
from collections.abc import AsyncIterable, Mapping
from types import TracebackType
from typing import Any

import httpx

from .._auth_store import AuthStore
from .._encode import Form, make_filter, query_string, to_body
from .._errors import SlonbaseError
from .._version import __version__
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
        self._headers = dict(headers or {})
        self._query = dict(query or {})
        self._owns_http = http_client is None
        self._http = http_client or httpx.AsyncClient()

        self.realtime = AsyncRealtimeService(self)
        self.files = AsyncFileService(self)
        self.collections = AsyncCollectionService(self)
        self.settings = AsyncSettingsService(self)
        self.logs = AsyncLogService(self)
        self.backups = AsyncBackupService(self)
        self.crons = AsyncCronService(self)
        self.sql = AsyncSQLService(self)
        self.health = AsyncHealthService(self)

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
        lang: str | None = None,
        auth_store: AuthStore | None = None,
    ) -> AsyncSlonbase:
        """The same client with other options, sharing its connections and, unless another is
        given, its sign-in::

            await sb.with_options(timeout=300).collection("reports").create({...})
        """
        return AsyncSlonbase(
            self.base_url,
            auth_store=auth_store or self.auth_store,
            lang=lang or self.lang,
            timeout=self.timeout if timeout is _UNSET else timeout,
            headers={**self._headers, **(headers or {})},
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

        It raises a ``ValueError`` for a text that ends with a backslash, which a filter can't hold.
        """
        return make_filter(raw, {**(params or {}), **values})

    def build_url(self, path: str) -> str:
        """The full address of a path of the API."""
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

    async def _request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | str | Form | AsyncIterable[bytes] | None = None,
        headers: Mapping[str, str] | None = None,
        slow: bool = False,
        stream: float | None = None,
    ) -> httpx.Response:
        """
        :param slow: The server may take any time to answer.
        :param stream: Leaves the answer to be read, waiting so many seconds at a time.
        """
        url = self.build_url(path)
        search = query_string({**self._query, **(query or {})})
        if search:
            url += ("&" if "?" in url else "?") + search

        sent = httpx.Headers({"User-Agent": f"slonbase-python/{__version__}", "Accept-Language": self.lang})
        if self.auth_store.token:
            sent["Authorization"] = self.auth_store.token
        sent.update(self._headers)
        sent.update(headers)

        timeout = httpx.Timeout(self.timeout, read=None if slow else stream or self.timeout)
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
            response = await self._http.send(request, stream=stream is not None)
            if stream is not None and not response.is_success:
                await response.aread()
        except httpx.HTTPError as error:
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
        raise SlonbaseError(
            f"The request failed with status {response.status_code}.",
            status=response.status_code,
            url=url,
            response=answer if isinstance(answer, dict) else None,
        )


def _json(response: httpx.Response) -> Any:
    try:
        return json.loads(response.content) if response.content else None
    except ValueError:
        return None
