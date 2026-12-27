# Generated from ../_async by scripts/generate_sync.py: change that file, not this one.
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .._encode import Form, Texts, joined, query_string, segment, to_batch_body

if TYPE_CHECKING:
    from .client import Slonbase


class Batch:
    """Record writes that all apply, or none. Batch requests must be on in the server's settings."""

    def __init__(self, client: Slonbase) -> None:
        self._client = client
        self._requests: list[dict[str, Any]] = []

    def collection(self, id_or_name: str) -> BatchCollection:
        return BatchCollection(self._requests, id_or_name)

    def send(self) -> list[dict[str, Any]]:
        """Sends the writes. The answers are in the same order: ``{"status", "body"}``."""
        body = to_batch_body(self._requests)
        try:
            answers: list[dict[str, Any]] = self._client._data("/api/batch", method="POST", body=body, kind=list)
        finally:
            # (of a request that was refused before it was sent, nobody closed the files)
            if isinstance(body, Form):
                body.close()
        return answers


class BatchCollection:
    def __init__(self, requests: list[dict[str, Any]], id_or_name: str) -> None:
        self._requests = requests
        self._path = f"/api/collections/{segment(id_or_name)}/records"

    def create(self, body: Mapping[str, Any], *, expand: Texts | None = None, fields: Texts | None = None) -> None:
        self._add("POST", "", body, expand=expand, fields=fields)

    def update(
        self, id: str, body: Mapping[str, Any], *, expand: Texts | None = None, fields: Texts | None = None
    ) -> None:
        self._add("PATCH", f"/{segment(id)}", body, expand=expand, fields=fields)

    def upsert(
        self,
        body: Mapping[str, Any],
        *,
        on_conflict: Texts | None = None,
        expand: Texts | None = None,
        fields: Texts | None = None,
    ) -> None:
        """Updates the record with the body's ``id``, or the ``on_conflict`` fields, or creates one."""
        self._add("PUT", "", body, onConflict=on_conflict, expand=expand, fields=fields)

    def delete(self, id: str) -> None:
        self._add("DELETE", f"/{segment(id)}", {})

    def _add(self, method: str, path: str, body: Mapping[str, Any], **query: Texts | None) -> None:
        search = query_string({name: joined(value) for name, value in query.items()})
        url = f"{self._path}{path}{'?' if search else ''}{search}"
        self._requests.append({"method": method, "url": url, "body": dict(body)})
