"""How values are written in a filter, an address and a body. Nothing here is public."""

from __future__ import annotations

import json
import math
import mimetypes
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path, PurePath
from typing import IO, Any
from urllib.parse import quote

from ._errors import not_found
from ._models import FileUpload

Texts = str | Sequence[str]


def segment(value: str) -> str:
    """A part of a path. An empty one would name the whole list."""
    if not value:
        raise not_found("")
    return check_path(quote(value, safe=""))


def check_path(path: str) -> str:
    """Refuses a path with a ``.`` or ``..`` in it.

    Quoting leaves them as they are, and httpx takes them for steps up the path: with an id of
    ``..``, a request about a record would be one about its collection.
    """
    address = re.split(r"[?#]", path, maxsplit=1)[0]
    parts = re.split(r"[/\\]", re.sub(r"[\t\r\n]", "", address))
    if any(re.fullmatch(r"(\.|%2e){1,2}[\0- ]*", part, re.IGNORECASE) for part in parts):
        raise not_found(path)
    return path


def joined(value: Texts | None) -> str | None:
    """A list as the text with commas that the API takes."""
    return value if value is None or isinstance(value, str) else ",".join(value)


def format_date(value: date) -> str:
    """A date as the API writes it: ``2030-01-02 03:04:05.678Z``."""
    if not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if value.tzinfo is None:
        raise ValueError(
            "The datetime has no time zone, so it could mean different times. "
            "Use datetime.now(timezone.utc), or .astimezone() for a local time."
        )
    return value.astimezone(timezone.utc).isoformat(sep=" ", timespec="milliseconds")[:23] + "Z"


# --- filters ---------------------------------------------------------------------------------------


def make_filter(raw: str, params: Mapping[str, Any]) -> str:
    # (one pass, so that a value that looks like a placeholder stays as it is)
    def replace(match: re.Match[str]) -> str:
        name = match[1]
        if name not in params:
            raise KeyError(f"The filter has {{:{name}}}, but no value was given for it.")
        return filter_value(params[name])

    return re.sub(r"\{:([^{}]+)\}", replace, raw)


def filter_value(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) and abs(value) < 2**53:
        return str(int(value))
    if isinstance(value, float):
        return number(value)
    # (a longer number is a double in a filter unless it is quoted)
    if isinstance(value, (int, Decimal)):
        text = format(value, "d" if isinstance(value, int) else "f")
    elif isinstance(value, str):
        text = str.__str__(value)  # (str() of an enum's member is its name)
    elif isinstance(value, date):
        text = format_date(value)
    elif isinstance(value, uuid.UUID):
        text = str(value)
    else:
        text = to_json(value)
    # A server up to 2.8.3 takes a backslash for an escape only before the closing quote. Written
    # like this a text ends where it should there too, unless its last character is a backslash.
    if text.endswith("\\"):
        raise ValueError("A filter can't hold a text that ends with a backslash.")
    mark = '"' if "'" in text and '"' not in text else "'"
    escaped = text.replace("\\", "\\\\").replace(mark, "\\" + mark)
    return mark + escaped + mark


def number(value: float) -> str:
    """A number without an exponent, which a filter can't have."""
    if not math.isfinite(value):
        raise ValueError(f"{value} isn't a number the API can take.")
    return format(Decimal(repr(float(value))), "f")


# --- addresses -------------------------------------------------------------------------------------


def query_string(query: Mapping[str, Any]) -> str:
    parts = []
    for key, value in query.items():
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if item is not None:
                parts.append(f"{quote(key, safe='')}={quote(_query_text(item), safe='')}")
    return "&".join(parts)


def _query_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, int):
        return str(int(value))
    if isinstance(value, date):
        return format_date(value)
    return to_json(value) if isinstance(value, dict) else str(value)


# --- bodies ----------------------------------------------------------------------------------------


def to_json(value: Any) -> str:
    return json.dumps(value, default=_json_default, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _json_default(value: Any) -> Any:
    if isinstance(value, date):
        return format_date(value)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (set, frozenset)):
        return list(value)
    if isinstance(value, (bytes, bytearray)) or _is_file(value):
        raise TypeError("A file must be the value of a field, or in its list. Wrap bytes in FileUpload(name, bytes).")
    raise TypeError(f"{type(value).__name__} can't be sent as JSON.")


File = tuple[str, tuple[str, Any, str]]


@dataclass
class Form:
    """A body with files: the rest of it goes along as JSON, so that it keeps its types."""

    data: dict[str, Any]
    files: list[File]
    opened: list[IO[bytes]] = field(default_factory=list)

    def close(self) -> None:
        for file in self.opened:
            file.close()


def to_body(body: Mapping[str, Any]) -> str | Form:
    if not any(_has_files(value) for value in body.values()):
        return to_json(body)
    form = Form({}, [])
    plain = {}
    try:
        for name, value in body.items():
            if not _has_files(value):
                plain[name] = value
                continue
            for item in value if isinstance(value, (list, tuple)) else [value]:
                if _is_file(item):
                    form.files.append((name, _open(item, form)))
                else:
                    form.data.setdefault(name, []).append(item)
        if plain:
            form.data["@jsonPayload"] = to_json(plain)
    except BaseException:
        form.close()
        raise
    return form


def to_batch_body(requests: Iterable[Mapping[str, Any]]) -> str | Form:
    form = Form({}, [])
    listed = []
    try:
        for index, request in enumerate(requests):
            body: dict[str, Any] = {}
            for name, value in request["body"].items():
                if not _has_files(value):
                    body[name] = value
                    continue
                items = value if isinstance(value, (list, tuple)) else [value]
                kept = [item for item in items if not _is_file(item)]
                key = name
                if kept:
                    # the names of files to keep stay in the field, and the new ones are added
                    body[name] = kept
                    key = name if name.startswith("+") or name.endswith("+") else f"{name}+"
                for item in items:
                    if _is_file(item):
                        form.files.append((f"requests.{index}.{key}", _open(item, form)))
            listed.append({**request, "body": body})
        payload = to_json({"requests": listed})
    except BaseException:
        form.close()
        raise
    if not form.files:
        return payload
    form.data["@jsonPayload"] = payload
    return form


def _is_file(value: Any) -> bool:
    return isinstance(value, (FileUpload, PurePath)) or (hasattr(value, "read") and not isinstance(value, type))


def _has_files(value: Any) -> bool:
    return _is_file(value) or (isinstance(value, (list, tuple)) and any(_is_file(item) for item in value))


def _open(value: Any, form: Form) -> tuple[str, Any, str]:
    content_type = None
    if isinstance(value, FileUpload):
        name, content, content_type = value.name, value.content, value.content_type
    elif isinstance(value, PurePath):
        name, content = value.name, Path(value).open("rb")  # noqa: SIM115 (the form closes it)
        form.opened.append(content)
    else:
        given = getattr(value, "name", None)
        name, content = PurePath(given).name if isinstance(given, str) else "file", value
    if content_type and re.search(r"[\0-\x1f\x7f]", content_type):
        # (it would start another header, and could name another field)
        raise ValueError("A content type can't have a line break.")
    return name, content, content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
