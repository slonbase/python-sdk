# Generated from ../_async by scripts/generate_sync.py: change that file, not this one.
"""Files, and what runs an installation, which is for superusers except the health check."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from .._encode import Texts, joined, query_string, segment
from .._errors import not_found
from .._models import FileUpload, ListResult, to_list

if TYPE_CHECKING:
    from .client import Slonbase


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
        path = f"/api/files/{segment(record['collectionId'])}/{segment(record['id'])}/{segment(filename)}"
        search = query_string({"thumb": thumb, "download": "1" if download else None, "token": token})
        return self._client.build_url(path) + (f"?{search}" if search else "")

    def get_token(self) -> str:
        """A token that opens protected files for a few minutes."""
        token: str = (self._client.send("/api/files/token", method="POST"))["token"]
        return token

    def download(
        self, record: Mapping[str, Any], filename: str, *, thumb: str | None = None, token: str | None = None
    ) -> bytes:
        """The content of a record's file."""
        if not filename:
            raise not_found("")
        path = f"/api/files/{segment(record['collectionId'])}/{segment(record['id'])}/{segment(filename)}"
        response = self._client._request("GET", path, query={"thumb": thumb, "token": token})
        return response.content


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
        return to_list(self._client.send("/api/collections", query=query), dict)

    def get_full_list(self, *, filter: str | None = None, sort: Texts | None = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        while True:
            result = self.get_list(page, 500, filter=filter, sort=sort)
            items += result.items
            if len(result.items) < result.per_page:
                return items
            page += 1

    def get_one(self, id_or_name: str) -> dict[str, Any]:
        if not id_or_name:
            raise not_found(self._client.build_url("/api/collections/"))
        return _dict(self._client.send(f"/api/collections/{segment(id_or_name)}"))

    def create(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return _dict(self._client.send("/api/collections", method="POST", body=body))

    def update(self, id_or_name: str, body: Mapping[str, Any]) -> dict[str, Any]:
        path = f"/api/collections/{segment(id_or_name)}"
        return _dict(self._client.send(path, method="PATCH", body=body))

    def delete(self, id_or_name: str) -> None:
        """Deletes a collection, with its records."""
        self._client.send(f"/api/collections/{segment(id_or_name)}", method="DELETE")

    def truncate(self, id_or_name: str) -> None:
        """Deletes every record of a collection."""
        self._client._request("DELETE", f"/api/collections/{segment(id_or_name)}/truncate", slow=True)

    def import_collections(
        self, collections: Sequence[Mapping[str, Any]], *, delete_missing: bool = False
    ) -> None:
        """Creates and updates collections in one transaction. With ``delete_missing``, collections
        and fields that aren't in the list are DELETED, with their data."""
        body = {"collections": list(collections), "deleteMissing": delete_missing}
        self._client._request("PUT", "/api/collections/import", body=body, slow=True)


class SettingsService(Service):
    def get_all(self) -> dict[str, Any]:
        return _dict(self._client.send("/api/settings"))

    def update(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Changes the settings that are given, and returns all of them."""
        return _dict(self._client.send("/api/settings", method="PATCH", body=body))

    def test_s3(self, filesystem: str = "storage") -> None:
        """Checks a file storage (``storage`` or ``backups``) by writing, reading and deleting a file."""
        self._client.send("/api/settings/test/s3", method="POST", body={"filesystem": filesystem})

    def test_email(self, collection: str, to_email: str, template: str) -> None:
        body = {"email": to_email, "template": template, "collection": collection}
        self._client.send("/api/settings/test/email", method="POST", body=body)


class LogService(Service):
    def get_list(
        self, page: int = 1, per_page: int = 30, *, filter: str | None = None, sort: Texts | None = None
    ) -> ListResult[dict[str, Any]]:
        query = {"page": page, "perPage": per_page, "filter": filter, "sort": joined(sort)}
        return to_list(self._client.send("/api/logs", query=query), dict)

    def get_one(self, id: str) -> dict[str, Any]:
        if not id:
            raise not_found(self._client.build_url("/api/logs/"))
        return _dict(self._client.send(f"/api/logs/{segment(id)}"))

    def get_stats(self, *, filter: str | None = None) -> list[dict[str, Any]]:
        """How many entries there were in each hour."""
        return list(self._client.send("/api/logs/stats", query={"filter": filter}))

    def truncate(self) -> None:
        """Deletes every log entry."""
        self._client.send("/api/logs", method="DELETE")


class BackupService(Service):
    def get_full_list(self) -> list[dict[str, Any]]:
        return list(self._client.send("/api/backups"))

    def create(self, name: str = "") -> None:
        """Makes a backup now. Without a name, the server chooses one."""
        self._client._request("POST", "/api/backups", body={"name": name}, slow=True)

    def upload(self, file: FileUpload | Path | IO[bytes]) -> None:
        self._client._request("POST", "/api/backups/upload", body={"file": file}, slow=True)

    def delete(self, key: str) -> None:
        self._client.send(f"/api/backups/{segment(key)}", method="DELETE")

    def restore(self, key: str) -> None:
        """REPLACES the installation's data with the backup's, and restarts it."""
        self._client._request("POST", f"/api/backups/{segment(key)}/restore", slow=True)

    def get_download_url(self, token: str, key: str) -> str:
        """The address to download a backup from, with an owner's file token."""
        return self._client.build_url(f"/api/backups/{segment(key)}?token={segment(token)}")


class CronService(Service):
    def get_full_list(self) -> list[dict[str, Any]]:
        return list(self._client.send("/api/crons"))

    def run(self, id: str) -> None:
        """Runs a job now."""
        self._client.send(f"/api/crons/{segment(id)}", method="POST")


class SQLService(Service):
    """The SQL console, where it is turned on. For owners."""

    def run(self, query: str) -> dict[str, Any]:
        response = self._client._request("POST", "/api/sql", body={"query": query}, slow=True)
        return _dict(response.json())


class HealthService(Service):
    def check(self) -> dict[str, Any]:
        return _dict(self._client.send("/api/health"))


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}
