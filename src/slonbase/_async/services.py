"""Files, and what runs an installation, which is for superusers except the health check."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from .._encode import Texts, joined, query_string, segment
from .._errors import not_found
from .._models import FileUpload, ListResult, to_list

if TYPE_CHECKING:
    from .client import AsyncSlonbase


class AsyncService:
    def __init__(self, client: AsyncSlonbase) -> None:
        self._client = client


class AsyncFileService(AsyncService):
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

    async def get_token(self) -> str:
        """A token that opens protected files for a few minutes."""
        token: str = (await self._client.send("/api/files/token", method="POST"))["token"]
        return token

    async def download(
        self, record: Mapping[str, Any], filename: str, *, thumb: str | None = None, token: str | None = None
    ) -> bytes:
        """The content of a record's file."""
        if not filename:
            raise not_found("")
        path = f"/api/files/{segment(record['collectionId'])}/{segment(record['id'])}/{segment(filename)}"
        response = await self._client._request("GET", path, query={"thumb": thumb, "token": token})
        return response.content


class AsyncCollectionService(AsyncService):
    """The collections themselves: their fields, rules and indexes."""

    async def get_list(
        self,
        page: int = 1,
        per_page: int = 30,
        *,
        filter: str | None = None,
        sort: Texts | None = None,
    ) -> ListResult[dict[str, Any]]:
        query = {"page": page, "perPage": per_page, "filter": filter, "sort": joined(sort)}
        return to_list(await self._client.send("/api/collections", query=query), dict)

    async def get_full_list(self, *, filter: str | None = None, sort: Texts | None = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        while True:
            result = await self.get_list(page, 500, filter=filter, sort=sort)
            items += result.items
            if len(result.items) < result.per_page:
                return items
            page += 1

    async def get_one(self, id_or_name: str) -> dict[str, Any]:
        if not id_or_name:
            raise not_found(self._client.build_url("/api/collections/"))
        return _dict(await self._client.send(f"/api/collections/{segment(id_or_name)}"))

    async def create(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return _dict(await self._client.send("/api/collections", method="POST", body=body))

    async def update(self, id_or_name: str, body: Mapping[str, Any]) -> dict[str, Any]:
        path = f"/api/collections/{segment(id_or_name)}"
        return _dict(await self._client.send(path, method="PATCH", body=body))

    async def delete(self, id_or_name: str) -> None:
        """Deletes a collection, with its records."""
        await self._client.send(f"/api/collections/{segment(id_or_name)}", method="DELETE")

    async def truncate(self, id_or_name: str) -> None:
        """Deletes every record of a collection."""
        await self._client._request("DELETE", f"/api/collections/{segment(id_or_name)}/truncate", slow=True)

    async def import_collections(
        self, collections: Sequence[Mapping[str, Any]], *, delete_missing: bool = False
    ) -> None:
        """Creates and updates collections in one transaction. With ``delete_missing``, collections
        and fields that aren't in the list are DELETED, with their data."""
        body = {"collections": list(collections), "deleteMissing": delete_missing}
        await self._client._request("PUT", "/api/collections/import", body=body, slow=True)


class AsyncSettingsService(AsyncService):
    async def get_all(self) -> dict[str, Any]:
        return _dict(await self._client.send("/api/settings"))

    async def update(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Changes the settings that are given, and returns all of them."""
        return _dict(await self._client.send("/api/settings", method="PATCH", body=body))

    async def test_s3(self, filesystem: str = "storage") -> None:
        """Checks a file storage (``storage`` or ``backups``) by writing, reading and deleting a file."""
        await self._client.send("/api/settings/test/s3", method="POST", body={"filesystem": filesystem})

    async def test_email(self, collection: str, to_email: str, template: str) -> None:
        body = {"email": to_email, "template": template, "collection": collection}
        await self._client.send("/api/settings/test/email", method="POST", body=body)


class AsyncLogService(AsyncService):
    async def get_list(
        self, page: int = 1, per_page: int = 30, *, filter: str | None = None, sort: Texts | None = None
    ) -> ListResult[dict[str, Any]]:
        query = {"page": page, "perPage": per_page, "filter": filter, "sort": joined(sort)}
        return to_list(await self._client.send("/api/logs", query=query), dict)

    async def get_one(self, id: str) -> dict[str, Any]:
        if not id:
            raise not_found(self._client.build_url("/api/logs/"))
        return _dict(await self._client.send(f"/api/logs/{segment(id)}"))

    async def get_stats(self, *, filter: str | None = None) -> list[dict[str, Any]]:
        """How many entries there were in each hour."""
        return list(await self._client.send("/api/logs/stats", query={"filter": filter}))

    async def truncate(self) -> None:
        """Deletes every log entry."""
        await self._client.send("/api/logs", method="DELETE")


class AsyncBackupService(AsyncService):
    async def get_full_list(self) -> list[dict[str, Any]]:
        return list(await self._client.send("/api/backups"))

    async def create(self, name: str = "") -> None:
        """Makes a backup now. Without a name, the server chooses one."""
        await self._client._request("POST", "/api/backups", body={"name": name}, slow=True)

    async def upload(self, file: FileUpload | Path | IO[bytes]) -> None:
        await self._client._request("POST", "/api/backups/upload", body={"file": file}, slow=True)

    async def delete(self, key: str) -> None:
        await self._client.send(f"/api/backups/{segment(key)}", method="DELETE")

    async def restore(self, key: str) -> None:
        """REPLACES the installation's data with the backup's, and restarts it."""
        await self._client._request("POST", f"/api/backups/{segment(key)}/restore", slow=True)

    def get_download_url(self, token: str, key: str) -> str:
        """The address to download a backup from, with an owner's file token."""
        return self._client.build_url(f"/api/backups/{segment(key)}?token={segment(token)}")


class AsyncCronService(AsyncService):
    async def get_full_list(self) -> list[dict[str, Any]]:
        return list(await self._client.send("/api/crons"))

    async def run(self, id: str) -> None:
        """Runs a job now."""
        await self._client.send(f"/api/crons/{segment(id)}", method="POST")


class AsyncSQLService(AsyncService):
    """The SQL console, where it is turned on. For owners."""

    async def run(self, query: str) -> dict[str, Any]:
        response = await self._client._request("POST", "/api/sql", body={"query": query}, slow=True)
        return _dict(response.json())


class AsyncHealthService(AsyncService):
    async def check(self) -> dict[str, Any]:
        return _dict(await self._client.send("/api/health"))


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}
