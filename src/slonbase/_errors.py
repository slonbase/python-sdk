from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, NamedTuple


class FieldError(NamedTuple):
    """What went wrong with one field, as the server reports it."""

    code: str
    message: str


class SlonbaseError(Exception):
    """A request that the server refused, or that got no answer.

    When the network failed, ``status`` is 0 and ``__cause__`` is the error from httpx.
    """

    def __init__(
        self,
        message: str = "",
        *,
        status: int = 0,
        url: str = "",
        response: Mapping[str, Any] | None = None,
    ) -> None:
        self.status = status
        """The HTTP status, or 0 when there was no answer."""
        self.url = _hidden(url)
        """The address that was requested, without a file token: errors end up in logs."""
        self.response: dict[str, Any] = dict(response or {})
        """The server's JSON answer (``{"status", "message", "data"}``), or ``{}``."""
        said = self.response.get("message")
        # (it may name an address, as where the server redirects to)
        self.message: str = _hidden((said if isinstance(said, str) else "") or message) or "The request failed."
        self._retry_after = ""
        super().__init__(self.message)

    def __str__(self) -> str:
        details = "; ".join(f"{name}: {error.message}" for name, error in self.field_errors.items())
        text = f"{self.message} ({details})" if details else self.message
        return f"[{self.status}] {text}" if self.status else text

    def __reduce__(self) -> Any:
        return _restore, (self.message, self.status, self.url, self.response)

    @property
    def field_errors(self) -> dict[str, FieldError]:
        """The errors of single fields, by the field's name."""
        data = self.response.get("data")
        if not isinstance(data, Mapping):
            return {}
        return {
            name: FieldError(str(error.get("code", "")), error["message"])
            for name, error in data.items()
            if isinstance(error, Mapping) and isinstance(error.get("message"), str)
        }


# (the address may also be within another one, and encoded for it once or more)
_FILE_TOKEN = re.compile(
    r"((?:[?&]|%(?:25)*(?:3f|26))token(?:=|%(?:25)*3d))(?:(?!%(?:25)*(?:26|23))[^&#\s'\"])+", re.IGNORECASE
)


def _hidden(text: str) -> str:
    """Without the file tokens of the addresses in it."""
    return _FILE_TOKEN.sub(r"\1***", text)


def _restore(message: str, status: int, url: str, response: dict[str, Any]) -> SlonbaseError:
    return SlonbaseError(message, status=status, url=url, response=response)


def not_found(url: str) -> SlonbaseError:
    message = "The requested resource wasn't found."
    return SlonbaseError(status=404, url=url, response={"status": 404, "message": message, "data": {}})
