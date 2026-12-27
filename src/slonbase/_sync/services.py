# Generated from ../_async by scripts/generate_sync.py: change that file, not this one.
"""Files, and what runs an installation, which is for superusers except the health check."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, cast

from .._encode import Texts, joined, query_string, segment
from .._errors import not_found
from .._models import FileUpload, ListResult, to_list
from ..types import Mail

if TYPE_CHECKING:
    from .client import Slonbase


_PAGE = ("items", "page", "perPage")


class Service:
    def __init__(self, client: Slonbase) -> None:
        self._client = client


class FileService(Service):
    def get_url(
        self,
        record: Mapping[str, Any],
        filename: str,
        *,
        thumb: str | None = None,
        download: bool = False,
        token: str | None = None,
    ) -> str:
        """The address of a record's file, or an empty text when the record has none.

        :param thumb: The size of a thumbnail, such as ``100x100``.
        :param download: Asks a browser to save the file rather than show it.
        :param token: A file token, for protected files.
        """
        if not filename:
            return ""
        path = f"/api/files/{segment(_collection(record))}/{segment(record['id'])}/{segment(filename)}"
        search = query_string({"thumb": thumb, "download": "1" if download else None, "token": token})
        return self._client.build_url(path) + (f"?{search}" if search else "")

    def get_token(self) -> str:
        """A token that opens protected files for a few minutes."""
        token: str = (self._client._data("/api/files/token", method="POST", has=("token",)))["token"]
        return token

    def download(
        self, record: Mapping[str, Any], filename: str, *, thumb: str | None = None, token: str | None = None
    ) -> bytes:
        """The content of a record's file."""
        if not filename:
            raise not_found("")
        path = f"/api/files/{segment(_collection(record))}/{segment(record['id'])}/{segment(filename)}"
        response = self._client._request("GET", path, query={"thumb": thumb, "token": token})
        return response.content

    def save(
        self,
        record: Mapping[str, Any],
        filename: str,
        path: str | Path,
        *,
        thumb: str | None = None,
        token: str | None = None,
    ) -> None:
        """Writes a record's file to ``path``, a part at a time, so that it can be of any size."""
        if not filename:
            raise not_found("")
        address = f"/api/files/{segment(_collection(record))}/{segment(record['id'])}/{segment(filename)}"
        self._client._save(address, path, {"thumb": thumb, "token": token})


class CollectionService(Service):
    """The collections themselves: their fields, rules and indexes."""

    def get_list(
        self,
        page: int = 1,
        per_page: int = 30,
        *,
        filter: str | None = None,
        sort: Texts | None = None,
    ) -> ListResult[dict[str, Any]]:
        query = {"page": page, "perPage": per_page, "filter": filter, "sort": joined(sort)}
        return to_list(self._client._data("/api/collections", query=query, has=_PAGE), dict)

    def get_full_list(self, *, filter: str | None = None, sort: Texts | None = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        while True:
            result = self.get_list(page, 500, filter=filter, sort=sort)
            items += result.items
            if not result.items or len(result.items) < result.per_page:
                return items
            page += 1

    def get_one(self, id_or_name: str) -> dict[str, Any]:
        if not id_or_name:
            raise not_found(self._client.build_url("/api/collections/"))
        return cast("dict[str, Any]", self._client._data(f"/api/collections/{segment(id_or_name)}"))

    def create(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return cast("dict[str, Any]", self._client._data("/api/collections", method="POST", body=body))

    def update(self, id_or_name: str, body: Mapping[str, Any]) -> dict[str, Any]:
        path = f"/api/collections/{segment(id_or_name)}"
        return cast("dict[str, Any]", self._client._data(path, method="PATCH", body=body))

    def delete(self, id_or_name: str) -> None:
        """Deletes a collection, with its records."""
        self._client._data(f"/api/collections/{segment(id_or_name)}", method="DELETE", kind=object)

    def get_scaffolds(self) -> dict[str, Any]:
        """What a new collection of each type starts with."""
        return cast("dict[str, Any]", self._client._data("/api/collections/meta/scaffolds"))

    def get_oauth2_providers(self) -> list[dict[str, Any]]:
        """The OAuth2 providers that can be set up."""
        return cast(
            "list[dict[str, Any]]", self._client._data("/api/collections/meta/oauth2-providers", kind=list)
        )

    def get_counts(self) -> dict[str, Any]:
        """How many records each collection has: ``counts``, by its id, and in ``estimated`` the ids of
        those that weren't counted one by one."""
        return cast("dict[str, Any]", self._client._data("/api/collections/meta/counts"))

    def get_time_series(self) -> dict[str, Any]:
        """What TimescaleDB does for time series; its ``timescaledb`` is ``None`` without it."""
        return cast("dict[str, Any]", self._client._data("/api/collections/meta/time-series"))

    def dry_run_view(self, query: str) -> Any:
        """The first rows of a view's query, without saving it."""
        path = "/api/collections/meta/dry-run-view"
        return self._client._data(path, method="POST", body={"query": query}, kind=object)

    def truncate(self, id_or_name: str) -> None:
        """Deletes every record of a collection."""
        self._client._data(
            f"/api/collections/{segment(id_or_name)}/truncate", method="DELETE", slow=True, kind=object
        )

    def import_collections(
        self, collections: Sequence[Mapping[str, Any]], *, delete_missing: bool = False
    ) -> None:
        """Creates and updates collections in one transaction. With ``delete_missing``, collections
        and fields that aren't in the list are DELETED, with their data."""
        body = {"collections": list(collections), "deleteMissing": delete_missing}
        self._client._data("/api/collections/import", body=body, method="PUT", slow=True, kind=object)


class SettingsService(Service):
    def get_all(self) -> dict[str, Any]:
        return cast("dict[str, Any]", self._client._data("/api/settings"))

    def update(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Changes the settings that are given, and returns all of them."""
        return cast("dict[str, Any]", self._client._data("/api/settings", method="PATCH", body=body))

    def test_s3(self, filesystem: str = "storage") -> None:
        """Checks a file storage (``storage`` or ``backups``) by writing, reading and deleting a file."""
        self._client._data("/api/settings/test/s3", method="POST", body={"filesystem": filesystem}, kind=object)

    def test_email(self, collection: str, to_email: str, template: str) -> None:
        body = {"email": to_email, "template": template, "collection": collection}
        self._client._data("/api/settings/test/email", method="POST", body=body, kind=object)

    def generate_apple_client_secret(
        self, client_id: str, team_id: str, key_id: str, private_key: str, duration: int
    ) -> str:
        """The client secret for signing in with Apple, which lasts ``duration`` seconds."""
        body = {
            "clientId": client_id,
            "teamId": team_id,
            "keyId": key_id,
            "privateKey": private_key,
            "duration": duration,
        }
        path = "/api/settings/apple/generate-client-secret"
        secret: str = (self._client._data(path, method="POST", body=body, has=("secret",)))["secret"]
        return secret

    def preview_mail(self, body: Mapping[str, Any]) -> Mail:
        """An email as it would be sent, with sample values: a ``template`` of an auth ``collection``,
        or your own ``subject``, ``body`` and ``layout``."""
        return cast(Mail, self._client._data("/api/settings/mail/preview", method="POST", body=body))

    def explain_rate_limits(self, method: str, path: str, audience: str = "") -> dict[str, Any]:
        """Which rate limits a request counts against: ``rules``. The ``audience`` is ``@auth`` for
        someone signed in."""
        body = {"method": method, "path": path, "audience": audience}
        return cast(
            "dict[str, Any]", self._client._data("/api/settings/rate-limits/explain", method="POST", body=body)
        )


class LogService(Service):
    def get_list(
        self,
        page: int = 1,
        per_page: int = 30,
        *,
        filter: str | None = None,
        sort: Texts | None = None,
        skip_total: bool = False,
        cursor: str | None = None,
    ) -> ListResult[dict[str, Any]]:
        """One page of the entries. New ones push older ones to later pages: to read many, page by
        ``cursor`` as with records, which needs slonbase 2.8.4."""
        query = {
            "page": page,
            "perPage": per_page,
            "filter": filter,
            "sort": joined(sort),
            "skipTotal": True if skip_total else None,
            "cursor": cursor,
        }
        return to_list(self._client._data("/api/logs", query=query, has=_PAGE), dict)

    def get_one(self, id: str) -> dict[str, Any]:
        if not id:
            raise not_found(self._client.build_url("/api/logs/"))
        return cast("dict[str, Any]", self._client._data(f"/api/logs/{segment(id)}"))

    def get_stats(self, *, filter: str | None = None) -> list[dict[str, Any]]:
        """How many entries there were in each hour."""
        return cast(
            "list[dict[str, Any]]", self._client._data("/api/logs/stats", query={"filter": filter}, kind=list)
        )

    def truncate(self) -> None:
        """Deletes every log entry."""
        self._client._data("/api/logs", method="DELETE", kind=object)


class BackupService(Service):
    def get_full_list(self) -> list[dict[str, Any]]:
        return cast("list[dict[str, Any]]", self._client._data("/api/backups", kind=list))

    def create(self, name: str = "") -> None:
        """Makes a backup now. Without a name, the server chooses one."""
        self._client._data("/api/backups", body={"name": name}, method="POST", slow=True, kind=object)

    def upload(self, file: FileUpload | Path | IO[bytes]) -> None:
        self._client._data("/api/backups/upload", body={"file": file}, method="POST", slow=True, kind=object)

    def delete(self, key: str) -> None:
        self._client._data(f"/api/backups/{segment(key)}", method="DELETE", kind=object)

    def restore(self, key: str, *, identity: str | None = None) -> None:
        """REPLACES the installation's data with the backup's, and restarts it.

        :param identity: The text of the identity file, for a backup encrypted for an offline key.
        """
        body = {"identity": identity} if identity else None
        self._client._data(
            f"/api/backups/{segment(key)}/restore", body=body, method="POST", slow=True, kind=object
        )

    def save(self, key: str, path: str | Path) -> None:
        """Writes a backup to ``path``, for an owner who is signed in. Only you can read a new file."""
        token = self._client.files.get_token()
        self._client._save(f"/api/backups/{segment(key)}", path, {"token": token}, 0o600)

    def get_download_url(self, token: str, key: str) -> str:
        """The address to download a backup from, with an owner's file token."""
        return self._client.build_url(f"/api/backups/{segment(key)}?token={segment(token)}")


class CronService(Service):
    def get_full_list(self) -> list[dict[str, Any]]:
        return cast("list[dict[str, Any]]", self._client._data("/api/crons", kind=list))

    def run(self, id: str) -> None:
        """Runs a job now."""
        self._client._data(f"/api/crons/{segment(id)}", method="POST", kind=object)


class SQLService(Service):
    """The SQL console, where it is turned on. For owners."""

    def run(self, query: str, *, max_rows: int | None = None) -> dict[str, Any]:
        """Runs a statement, and returns ``max_rows`` of its rows at most."""
        body = {"query": query} if max_rows is None else {"query": query, "maxRows": max_rows}
        return cast("dict[str, Any]", self._client._data("/api/sql", method="POST", body=body, slow=True))

    def get_status(self) -> dict[str, Any]:
        """Whether the console is on (``enabled``), whether it may write (``writes``), and its limits."""
        return cast("dict[str, Any]", self._client._data("/api/sql"))


class HealthService(Service):
    def check(self) -> dict[str, Any]:
        return cast("dict[str, Any]", self._client._data("/api/health"))


def _collection(record: Mapping[str, Any]) -> str:
    # (`fields` may have left out one of them)
    return str(record.get("collectionId") or record["collectionName"])
