from __future__ import annotations

import inspect  # async only
import random
import re
import time
import webbrowser
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from .._auth_store import AuthStore, token_payload
from .._encode import Texts, joined, make_filter, number, segment, to_json
from .._errors import SlonbaseError, not_found
from .._models import (
    AggregateResult,
    AuthResult,
    HistoryEntry,
    ImportResult,
    ListResult,
    Record,
    RecordEvent,
    to_history,
    to_list,
    to_record,
)
from .._sse import OAUTH2, topic_key
from .realtime import AsyncSubscription

if TYPE_CHECKING:
    from .client import AsyncSlonbase

_CHUNK = 256 * 1024
_PAGE = ("items", "page", "perPage")


class AsyncRecordService:
    """The records of one collection: reading, writing and signing in."""

    def __init__(self, client: AsyncSlonbase, id_or_name: str) -> None:
        if not id_or_name:
            raise ValueError("A collection needs a name.")
        self._client = client
        self.id_or_name = id_or_name
        self._collection_path = f"/api/collections/{segment(id_or_name)}"
        self._path = f"{self._collection_path}/records"

    # --- reading and writing -----------------------------------------------------------------------

    async def get_list(
        self,
        page: int = 1,
        per_page: int = 30,
        *,
        filter: str | None = None,
        sort: Texts | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
        skip_total: bool = False,
        cursor: str | None = None,
    ) -> ListResult[Record]:
        """One page of the records.

        :param filter: A condition; put values in it with ``sb.filter()``.
        :param sort: Fields to sort by, ``-`` for descending: ``"-created,title"``.
        :param expand: Relations to include.
        :param fields: Fields to return, in place of all.
        :param skip_total: Doesn't count the total, which makes large lists faster.
        :param cursor: Asks for pages by position: an empty text for the first one, then each
            result's ``cursor``. ``page`` is then ignored. Needs slonbase 2.8.
        """
        query = {
            "page": page,
            "perPage": per_page,
            "filter": filter,
            "sort": joined(sort),
            "expand": joined(expand),
            "fields": joined(fields),
            "skipTotal": True if skip_total else None,
            "cursor": cursor,
        }
        return to_list(await self._client._data(self._path, query=query, has=_PAGE))

    async def get_full_list(
        self,
        *,
        batch: int = 1000,
        filter: str | None = None,
        sort: Texts | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> list[Record]:
        """Every record, asked for ``batch`` at a time. For very many, see :meth:`iterate`."""
        # (each page would be shuffled anew, and repeat records of the others)
        shuffled = re.match(r"\s*[+-]?@random\s*(,|$)", joined(sort) or "") is not None
        pages = self._pages(batch, filter=filter, sort=None if shuffled else sort, expand=expand, fields=fields)
        records = [record async for page in pages for record in page]
        if shuffled:
            random.shuffle(records)
        return records

    async def iterate(
        self,
        *,
        batch: int = 500,
        filter: str | None = None,
        sort: Texts | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> AsyncIterator[Record]:
        """Every record, one after another, without holding them all in memory::

        async for post in sb.collection("posts").iterate(sort="created"):
            print(post.id)
        """
        async for page in self._pages(batch, filter=filter, sort=sort, expand=expand, fields=fields):
            for record in page:
                yield record

    async def _pages(self, batch: int, **options: Any) -> AsyncIterator[list[Record]]:
        """Where the server can, each page starts after the last record of the one before, so that
        records added or removed meanwhile make it neither skip nor repeat any."""
        if batch < 1:
            raise ValueError("`batch` must be more than 0.")
        order = joined(options.get("sort")) or ""
        cursor: str | None = ""
        page = 1
        while True:
            try:
                result = await self.get_list(page, batch, skip_total=True, cursor=cursor, **options)
            except SlonbaseError as error:
                # (some orders have no cursor, such as `@random`; what else is wrong fails again)
                if cursor != "" or error.status != 400:
                    raise
                cursor = None
                if "@nearest" in order:
                    # (pages could repeat and miss some of those at the same distance)
                    options["sort"] = f"{order},id"
                result = await self.get_list(page, batch, skip_total=True, **options)
                if "@random" in order and len(result.items) >= result.per_page:
                    more = await self.get_list(2, batch, skip_total=True, **options)
                    if more.items:
                        raise ValueError(
                            "`@random` shuffles each page anew, so that pages repeat and miss records. "
                            "Use get_full_list() with `@random` first, or a larger `batch`."
                        ) from None
            yield result.items
            # (there is none from an older server)
            asked, cursor = cursor, None if cursor is None else result.cursor
            if cursor == "":
                return
            if cursor is not None and cursor == asked:
                raise SlonbaseError("The server gave the same page twice.", url=self._client.build_url(self._path))
            # (the server may give fewer at a time than asked for)
            if cursor is None and (not result.items or len(result.items) < result.per_page):
                return
            page += 1

    async def get_first_list_item(
        self,
        filter: str,
        *,
        sort: Texts | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> Record:
        """The first record a filter finds; a ``SlonbaseError`` with status 404 when there is none."""
        result = await self.get_list(1, 1, filter=filter, sort=sort, expand=expand, fields=fields, skip_total=True)
        if not result.items:
            raise not_found(self._client.build_url(self._path))
        return result.items[0]

    async def get_one(self, id: str, *, expand: Texts | None = None, fields: Texts | None = None) -> Record:
        return to_record(await self._client._data(self._one(id), query=_shape(expand, fields)))

    async def create(
        self, body: Mapping[str, Any], *, expand: Texts | None = None, fields: Texts | None = None
    ) -> Record:
        """Creates a record. A file is an open file, a ``Path`` or a ``FileUpload``."""
        return to_record(await self._client._data(self._path, method="POST", body=body, query=_shape(expand, fields)))

    async def update(
        self, id: str, body: Mapping[str, Any], *, expand: Texts | None = None, fields: Texts | None = None
    ) -> Record:
        """Changes a record. When it is the signed-in one, ``auth_store.record`` changes with it."""
        query = _shape(expand, fields)
        record = to_record(await self._client._data(self._one(id), method="PATCH", body=body, query=query))
        self._keep_signed_in(id, record)
        return record

    async def upsert(
        self,
        body: Mapping[str, Any],
        *,
        on_conflict: Texts | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> Record:
        """Updates the record with the body's ``id``, or creates one. With ``on_conflict``, the
        record is found by the fields of a unique index instead::

            upsert({"sku": "A-100", "price": 12}, on_conflict="sku")

        Needs slonbase 2.8.
        """
        query = {"onConflict": joined(on_conflict), **_shape(expand, fields)}
        record = to_record(await self._client._data(self._path, method="PUT", body=body, query=query))
        self._keep_signed_in(str(record.get("id") or body.get("id") or ""), record)
        return record

    async def delete(self, id: str) -> None:
        """Deletes a record. When it is the signed-in one, this signs out."""
        await self._client._data(self._one(id), method="DELETE", kind=object)
        if self._is_signed_in(id):
            self._client.auth_store.clear()

    # --- realtime ----------------------------------------------------------------------------------

    def subscribe(
        self,
        topic: str = "*",
        *,
        filter: str | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
        on_reconnect: Callable[[], object] | None = None,
    ) -> AsyncSubscription[RecordEvent]:
        """Listens to the changes of every record (``"*"``) or of one (its id)::

            async with sb.collection("posts").subscribe() as events:
                async for event in events:
                    print(event.action, event.record.id)

        :param on_reconnect: Runs when a lost connection is back. Events from the time between
            aren't sent again, so this is where to load your data anew.
        """
        name = f"{self.id_or_name}/{topic}"
        key = topic_key(name, {"filter": filter, "expand": joined(expand), "fields": joined(fields)})
        return AsyncSubscription(self._client, {key: name}, _to_event, on_reconnect)

    # --- what slonbase adds ------------------------------------------------------------------------

    async def aggregate(
        self,
        aggregate: Texts = "count()",
        *,
        group_by: Texts | None = None,
        filter: str | None = None,
        sort: Texts | None = None,
        page: int = 1,
        per_page: int = 30,
    ) -> AggregateResult:
        """Counts, sums, averages and extremes, calculated by the database over the records the
        caller may list::

            aggregate(["count()", "sum(amount) as total"], group_by="status", sort="-total")

        Needs slonbase 2.8.
        """
        query = {
            "aggregate": joined(aggregate),
            "groupBy": joined(group_by),
            "filter": filter,
            "sort": joined(sort),
            "page": page,
            "perPage": per_page,
        }
        data = await self._client._data(f"{self._collection_path}/aggregate", query=query, has=_PAGE)
        return AggregateResult(items=data["items"], page=data["page"], per_page=data["perPage"])

    async def search(
        self,
        text: str,
        search_in: Texts,
        *,
        page: int = 1,
        per_page: int = 30,
        filter: str | None = None,
        sort: Texts = "-@rank",
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> ListResult[Record]:
        """Full-text search, the best match first. The text can be what a user typed: quotes make a
        phrase, ``or`` an alternative and ``-`` leaves a word out. Needs slonbase 2.8.

        :param search_in: The fields of a full-text index of the collection: all of them, in any order.
        """
        if not search_in:
            raise ValueError("`search_in` must name the fields of a full-text index.")
        # (a backslash means nothing in a search, and one at the end is refused)
        words = text.replace("\\", " ")
        match = make_filter("fts({:fields}, {:words}) = true", {"fields": joined(search_in), "words": words})
        # (the closing parenthesis on a line of its own: a filter may end in a comment)
        both = f"{match} && ({filter}\n)" if filter and filter.strip() else match
        return await self.get_list(page, per_page, filter=both, sort=sort, expand=expand, fields=fields)

    async def nearest(
        self,
        field: str,
        target: Iterable[float] | Mapping[str, float],
        *,
        page: int = 1,
        per_page: int = 30,
        filter: str | None = None,
        sort: Texts | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> ListResult[Record]:
        """The records closest to a vector or a place first, by a ``vector``, ``geoPoint`` or
        ``geography`` field. Needs slonbase 2.8.

        :param target: The numbers of a vector (a NumPy array works too), or a place:
            ``{"lon": 23.32, "lat": 42.69}`` or ``(lon, lat)``.
        :param sort: Orders the records at the same distance.
        """
        values = (target["lon"], target["lat"]) if isinstance(target, Mapping) else target
        numbers = [float(value) for value in values]
        if not numbers:
            raise ValueError("`target` must have numbers.")
        # (the database keeps vectors with 9 digits at most: more only make the address longer)
        shown = [number(float(f"{n:.9g}") if len(numbers) > 2 else n) for n in numbers]
        order = f"@nearest({field},[{','.join(shown)}])"
        if sort:
            order += f",{joined(sort)}"
        return await self.get_list(page, per_page, filter=filter, sort=order, expand=expand, fields=fields)

    async def get_history(self, id: str, *, page: int = 1, per_page: int = 30) -> ListResult[HistoryEntry]:
        """The changes of a record, the newest first, with who made them. The collection must have
        ``history`` turned on. Needs slonbase 2.8."""
        query = {"page": page, "perPage": per_page}
        data = await self._client._data(f"{self._one(id)}/history", query=query, has=_PAGE)
        return to_list(data, to_history)

    async def import_records(
        self,
        data: Iterable[Mapping[str, Any]] | str | bytes | Path | IO[bytes],
        *,
        format: str | None = None,
        atomic: bool = False,
        realtime: bool = False,
    ) -> ImportResult:
        """Loads many records at once, for superusers. Rows that fail are listed in the answer, and
        the others are loaded unless ``atomic`` is set. API rules and hooks don't run. Needs
        slonbase 2.8.

        :param data: Records, of which a generator is sent as it goes; or CSV or NDJSON as a text,
            bytes, a ``Path`` or an open binary file.
        :param format: ``csv`` or ``ndjson``, for anything but records.
        :param atomic: Loads nothing if any row fails.
        :param realtime: Sends realtime events for the new records.
        """
        is_content = isinstance(data, (str, bytes, bytearray, Path)) or hasattr(data, "read")
        if not is_content:
            format = "ndjson"
        elif format not in ("csv", "ndjson"):
            raise ValueError('`format` must be "csv" or "ndjson".')
        result = await self._client._data(
            f"{self._collection_path}/import",
            method="POST",
            query={"format": format, "atomic": atomic or None, "realtime": realtime or None},
            body=_chunks(data),
            headers={"Content-Type": "text/csv" if format == "csv" else "application/x-ndjson"},
            slow=True,
            has=("imported", "failed", "errors"),
        )
        return ImportResult(result["imported"], result["failed"], result["errors"])

    async def refresh(self) -> None:
        """Runs a materialized view's query again, for superusers. Needs slonbase 2.8."""
        await self._client._data(f"{self._collection_path}/refresh", method="POST", slow=True, kind=object)

    # --- signing in --------------------------------------------------------------------------------

    async def list_auth_methods(self) -> dict[str, Any]:
        """The ways to sign in to this collection."""
        methods: dict[str, Any] = await self._client._data(f"{self._collection_path}/auth-methods")
        return methods

    async def auth_with_password(
        self,
        identity: str,
        password: str,
        *,
        mfa_id: str | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> AuthResult:
        """Signs in with an email (or another identity field) and a password. When a second factor
        is needed, this raises a ``SlonbaseError`` with status 401, whose ``response["mfaId"]`` goes
        with the second sign-in."""
        body = {"identity": identity, "password": password}
        return await self._sign_in("auth-with-password", body, mfa_id, expand, fields)

    async def request_otp(self, email: str) -> str:
        """Emails a one-time password, and returns the ``otp_id`` to sign in with."""
        path = f"{self._collection_path}/request-otp"
        otp_id: str = (await self._client._data(path, method="POST", body={"email": email}, has=("otpId",)))["otpId"]
        return otp_id

    async def auth_with_otp(
        self,
        otp_id: str,
        password: str,
        *,
        mfa_id: str | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> AuthResult:
        """Signs in with the one-time password that was emailed."""
        return await self._sign_in("auth-with-otp", {"otpId": otp_id, "password": password}, mfa_id, expand, fields)

    async def auth_with_oauth2_code(
        self,
        provider: str,
        code: str,
        code_verifier: str,
        redirect_url: str,
        *,
        create_data: Mapping[str, Any] | None = None,
        mfa_id: str | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> AuthResult:
        """Signs in with the code an OAuth2 provider gave. ``list_auth_methods()`` has each
        provider's address and ``codeVerifier``.

        :param create_data: Fields of the record, if this sign-in creates one.
        """
        body: dict[str, Any] = {
            "provider": provider,
            "code": code,
            "codeVerifier": code_verifier,
            "redirectURL": redirect_url,
        }
        if create_data:
            body["createData"] = create_data
        return await self._sign_in("auth-with-oauth2", body, mfa_id, expand, fields)

    async def auth_with_oauth2(
        self,
        provider: str,
        open_url: Callable[[str], object] = webbrowser.open,
        *,
        scopes: Iterable[str] = (),
        create_data: Mapping[str, Any] | None = None,
        timeout: float = 300,
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> AuthResult:
        """Signs in with an OAuth2 provider in the browser of whoever runs the program, for desktop
        and command line apps. The provider's app needs ``https://YOUR-SERVER/api/oauth2-redirect``
        as its redirect address. A web app sends its visitors to the provider itself, and uses
        :meth:`auth_with_oauth2_code`.

        :param open_url: Shows the provider's page, by default in the web browser.
        :param scopes: Scopes to ask for in place of the provider's usual ones.
        :param create_data: Fields of the record, if this sign-in creates one.
        :param timeout: How many seconds to wait for the person, give or take half a minute.
        """
        methods = await self.list_auth_methods()
        found = next((p for p in methods["oauth2"]["providers"] if p["name"] == provider), None)
        if found is None:
            raise ValueError(f"The provider {provider!r} isn't set up for this collection.")
        redirect_url = self._client.build_url("/api/oauth2-redirect")
        ends = time.monotonic() + timeout
        answers = AsyncSubscription(self._client, {OAUTH2: OAUTH2}, lambda _, data: data, None)
        async with answers:
            # (the provider hands the state on to the server, which sends the code to this connection)
            state = answers._client_id
            address = urlsplit(found["authURL"] + quote(redirect_url, safe=""))
            if address.scheme not in ("http", "https"):
                # (a browser would open a local file, or another program)
                raise SlonbaseError("The provider's address isn't one of the web.")
            query = {**dict(parse_qsl(address.query, keep_blank_values=True)), "state": state}
            if scopes:
                query["scope"] = scopes if isinstance(scopes, str) else " ".join(scopes)
            opened = open_url(urlunsplit(address._replace(query=urlencode(query, quote_via=quote))))
            if inspect.isawaitable(opened):  # async only
                opened = await opened  # async only
            if open_url is webbrowser.open and not opened:
                raise SlonbaseError(
                    "No web browser was found: give an `open_url` that shows the address, such as print."
                )
            answer = await answers._wait_for(lambda data: isinstance(data, dict) and data.get("state") == state, ends)
        if answer.get("error") or not answer.get("code"):
            raise SlonbaseError(f"The provider didn't sign you in: {answer.get('error') or 'it gave no code'}.")
        return await self.auth_with_oauth2_code(
            provider,
            answer["code"],
            found["codeVerifier"],
            redirect_url,
            create_data=create_data,
            expand=expand,
            fields=fields,
        )

    async def auth_refresh(self, *, expand: Texts | None = None, fields: Texts | None = None) -> AuthResult:
        """Trades the token for a new one, with the record as it is now. If someone signs in or out
        meanwhile, that stands."""
        return await self._sign_in("auth-refresh", None, None, expand, fields)

    async def impersonate(self, id: str, duration: int = 0) -> AsyncSlonbase:
        """A client that acts as a record, for superusers, and shares this one's connections.

        :param duration: How many seconds the token lasts, in place of the collection's setting.
        """
        path = f"{self._collection_path}/impersonate/{segment(id)}"
        data = await self._client._data(path, method="POST", body={"duration": duration}, has=("token", "record"))
        return self._client.with_options(auth_store=AuthStore(data["token"], to_record(data["record"])))

    async def revoke_tokens(self, id: str) -> None:
        """Signs a record out everywhere: all its tokens stop working. For the record itself, which
        signs this client out too, or a superuser."""
        await self._client._data(f"{self._one(id)}/revoke-tokens", method="POST", kind=object)
        if self._is_signed_in(id):
            self._client.auth_store.clear()

    # --- the account -------------------------------------------------------------------------------

    async def request_password_reset(self, email: str) -> None:
        await self._post("request-password-reset", {"email": email})

    async def confirm_password_reset(self, token: str, password: str, password_confirm: str) -> None:
        """Sets a new password. When it is the signed-in record's, this signs out: its tokens ended."""
        body = {"token": token, "password": password, "passwordConfirm": password_confirm}
        await self._post("confirm-password-reset", body)
        if self._is_about(token):
            self._client.auth_store.clear()

    async def request_verification(self, email: str) -> None:
        await self._post("request-verification", {"email": email})

    async def confirm_verification(self, token: str) -> None:
        """Confirms an email. When it is the signed-in record's, ``auth_store.record`` says so too."""
        await self._post("confirm-verification", {"token": token})
        store = self._client.auth_store
        if store.record and self._is_about(token):
            store.save(store.token, Record({**store.record, "verified": True}))

    async def request_email_change(self, new_email: str) -> None:
        await self._post("request-email-change", {"newEmail": new_email})

    async def confirm_email_change(self, token: str, password: str) -> None:
        """Confirms a new email. When it is the signed-in record's, this signs out: its tokens ended."""
        await self._post("confirm-email-change", {"token": token, "password": password})
        if self._is_about(token):
            self._client.auth_store.clear()

    # --- helpers -----------------------------------------------------------------------------------

    def _one(self, id: str) -> str:
        # (without an id the address would be the list's)
        if not id:
            raise not_found(self._client.build_url(f"{self._path}/"))
        return f"{self._path}/{segment(id)}"

    async def _post(self, action: str, body: Mapping[str, Any]) -> None:
        await self._client._data(f"{self._collection_path}/{action}", method="POST", body=body, kind=object)

    async def _sign_in(
        self,
        action: str,
        body: Mapping[str, Any] | None,
        mfa_id: str | None,
        expand: Texts | None,
        fields: Texts | None,
    ) -> AuthResult:
        if body is not None and mfa_id:
            body = {**body, "mfaId": mfa_id}
        path = f"{self._collection_path}/{action}"
        if fields:
            # (these pick from the whole answer, and the client can't do without its two parts)
            names = [name.strip() for name in (joined(fields) or "").split(",")]
            for needed in ("token", "record"):
                if not any(name == "*" or re.split(r"[.:]", name)[0] == needed for name in names):
                    names.append(needed)
            fields = ",".join(names)
        query = _shape(expand, fields)
        store = self._client.auth_store
        before = store.token
        data = await self._client._data(path, method="POST", body=body, query=query, has=("token", "record"))
        result = AuthResult(data["token"], to_record(data["record"]), data.get("meta") or {})
        # (a renewal must not undo a sign-out, or another sign-in, of the time it took)
        if body is not None or store.token == before:
            store.save(result.token, result.record)
        return result

    def _is_signed_in(self, id: str) -> bool:
        record = self._client.auth_store.record
        return (
            record is not None
            and record.get("id") == id
            # (the server finds a collection by its name in any case)
            and self.id_or_name.lower()
            in (str(record.get("collectionId")).lower(), str(record.get("collectionName")).lower())
        )

    def _is_about(self, token: str) -> bool:
        """Whether a token from an email is for the signed-in record."""
        record = self._client.auth_store.record
        payload = token_payload(token)
        return (
            record is not None
            and bool(payload.get("id"))
            and (payload["id"], payload.get("collectionId")) == (record.get("id"), record.get("collectionId"))
        )

    def _keep_signed_in(self, id: str, updated: Record) -> None:
        store = self._client.auth_store
        if store.record is None or not self._is_signed_in(id):
            return
        merged = Record({**store.record, **updated})
        expand = {**(store.record.get("expand") or {}), **(updated.get("expand") or {})}
        if expand:
            merged["expand"] = Record(expand)
        store.save(store.token, merged)


def _to_event(_: str, data: Any) -> RecordEvent:
    return RecordEvent(data["action"], to_record(data["record"]))


def _shape(expand: Texts | None, fields: Texts | None) -> dict[str, str | None]:
    return {"expand": joined(expand), "fields": joined(fields)}


async def _chunks(data: Any) -> AsyncIterator[bytes]:
    """The body of an import, a part at a time."""
    if isinstance(data, str):
        yield data.encode()
    elif isinstance(data, (bytes, bytearray)):
        yield bytes(data)
    elif isinstance(data, Path):
        with data.open("rb") as file:
            while chunk := file.read(_CHUNK):
                yield chunk
    elif hasattr(data, "read"):
        while chunk := data.read(_CHUNK):
            yield chunk if isinstance(chunk, bytes) else chunk.encode()
    else:
        lines = bytearray()
        for record in data:
            lines += to_json(record).encode() + b"\n"
            if len(lines) >= _CHUNK:
                yield bytes(lines)
                lines.clear()
        yield bytes(lines)
