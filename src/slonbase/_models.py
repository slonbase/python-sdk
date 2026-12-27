from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import IO, Any, Generic, TypeVar

T = TypeVar("T")


class Record(dict[str, Any]):
    """A record: a ``dict`` whose fields can also be read as attributes.

    ``post["title"]`` and ``post.title`` are the same. Use the first for a field named like a
    method of ``dict``, such as ``items``.
    """

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"The record has no field {name!r}.") from None

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value

    def __delattr__(self, name: str) -> None:
        try:
            del self[name]
        except KeyError:
            raise AttributeError(f"The record has no field {name!r}.") from None

    def __repr__(self) -> str:
        return f"Record({super().__repr__()})"


def to_record(data: Mapping[str, Any]) -> Record:
    """A record from the server's JSON, with the records of its ``expand``."""
    record = Record(data)
    expand = record.get("expand")
    if isinstance(expand, dict):
        record["expand"] = Record({name: _expanded(value) for name, value in expand.items()})
    return record


def _expanded(value: Any) -> Any:
    if isinstance(value, list):
        return [_expanded(item) for item in value]
    return to_record(value) if isinstance(value, dict) else value


@dataclass
class ListResult(Generic[T]):
    """One page of a list."""

    items: list[T]
    page: int
    per_page: int
    total_items: int
    """How many there are on all pages, or -1 when the total wasn't counted."""
    total_pages: int
    cursor: str | None = None
    """What to ask the next page with, when the list was asked for by cursor: empty after the last."""


@dataclass
class AggregateResult:
    """One page of the groups of an aggregate."""

    items: list[dict[str, Any]]
    page: int
    per_page: int


@dataclass
class AuthResult:
    """A sign-in."""

    token: str = field(repr=False)
    record: Record
    meta: dict[str, Any] = field(default_factory=dict, repr=False)
    """What the OAuth2 provider said, after an OAuth2 sign-in."""


@dataclass
class HistoryEntry:
    """One change of a record."""

    id: int
    action: str
    """``create``, ``update`` or ``delete``."""
    created: str
    actor: dict[str, Any] | None
    """Who made it; ``None`` when nobody was signed in."""
    before: Record | None
    """The record before the change; ``None`` for a create."""
    after: Record | None
    """The record after the change; ``None`` for a delete."""


@dataclass
class RecordEvent:
    """A change of a record, as it happens."""

    action: str
    """``create``, ``update`` or ``delete``."""
    record: Record


@dataclass
class Message:
    """What came on a realtime topic."""

    topic: str
    data: Any


@dataclass
class ImportResult:
    """What a bulk import did."""

    imported: int
    failed: int
    errors: list[dict[str, Any]]
    """The first 1000 rows that failed: ``{"row", "data"}``, with rows counted from 1."""


@dataclass
class FileUpload:
    """A file to upload, with its name. Open files and paths can also be given as they are."""

    name: str
    content: bytes | IO[bytes]
    content_type: str | None = None


def to_list(data: Mapping[str, Any], convert: Any = to_record) -> ListResult[Any]:
    return ListResult(
        items=[convert(item) for item in data["items"]],
        page=data["page"],
        per_page=data["perPage"],
        total_items=data.get("totalItems", -1),
        total_pages=data.get("totalPages", -1),
        cursor=data.get("cursor"),
    )


def to_history(data: Mapping[str, Any]) -> HistoryEntry:
    before, after = data.get("before"), data.get("after")
    return HistoryEntry(
        id=data["id"],
        action=data["action"],
        created=data["created"],
        actor=data.get("actor"),
        before=None if before is None else to_record(before),
        after=None if after is None else to_record(after),
    )
