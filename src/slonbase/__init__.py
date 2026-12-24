"""The Python client for slonbase, the open-source backend platform on PostgreSQL."""

from ._async.client import AsyncSlonbase
from ._auth_store import AuthStore
from ._errors import FieldError, SlonbaseError
from ._models import (
    AggregateResult,
    AuthResult,
    FileUpload,
    HistoryEntry,
    ImportResult,
    ListResult,
    Message,
    Record,
    RecordEvent,
)
from ._sync.client import Slonbase
from ._version import __version__

__all__ = [
    "AggregateResult",
    "AsyncSlonbase",
    "AuthResult",
    "AuthStore",
    "FieldError",
    "FileUpload",
    "HistoryEntry",
    "ImportResult",
    "ListResult",
    "Message",
    "Record",
    "RecordEvent",
    "Slonbase",
    "SlonbaseError",
    "__version__",
]
