from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from typing import Any

from ._models import Record

_API_KEY_PREFIX = "sb_"
_SUPERUSERS_ID = "pbc_3142635823"

Listener = Callable[[str, "Record | None"], None]


def token_payload(token: str) -> dict[str, Any]:
    """What a token says, without checking its signature; ``{}`` when it can't be read."""
    try:
        part = token.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError, RecursionError):
        return {}
    return payload if isinstance(payload, dict) else {}


class AuthStore:
    """Who is signed in, kept in memory.

    To keep a sign-in somewhere else, listen with :meth:`on_change` and give it back with
    :meth:`save`.
    """

    def __init__(self, token: str = "", record: Record | None = None) -> None:
        self._state: tuple[str, Record | None] = (token, record)
        self._listeners: list[Listener] = []

    def __repr__(self) -> str:
        # (never the token: this ends up in logs)
        who = "API key" if self.token.startswith(_API_KEY_PREFIX) else self.record and self.record.get("id")
        return f"<AuthStore {who or ('signed in' if self.token else 'signed out')}>"

    @property
    def token(self) -> str:
        return self._state[0]

    @property
    def record(self) -> Record | None:
        """The signed-in record; ``None`` when signed out, or with an API key."""
        return self._state[1]

    @property
    def is_valid(self) -> bool:
        """Whether there is a token that hasn't run out. The server may still refuse it."""
        if self.token.startswith(_API_KEY_PREFIX):
            return True
        payload = token_payload(self.token)
        expires = payload.get("exp")
        return bool(payload) and (not isinstance(expires, (int, float)) or expires > time.time())

    @property
    def is_superuser(self) -> bool:
        """Whether a superuser is signed in, or an API key is used."""
        if self.token.startswith(_API_KEY_PREFIX):
            return True
        payload = token_payload(self.token)
        return payload.get("type") == "auth" and payload.get("collectionId") == _SUPERUSERS_ID

    def save(self, token: str, record: Record | None = None) -> None:
        self._state = (token, record)
        failure: Exception | None = None
        for listener in list(self._listeners):
            # (one that fails must not keep another from saving a sign-out)
            try:
                listener(token, record)
            except Exception as error:
                failure = failure or error
        if failure:
            raise failure

    def clear(self) -> None:
        """Signs out this client. The token itself stays valid: see ``revoke_tokens()``."""
        self.save("", None)

    def on_change(self, listener: Listener) -> Callable[[], None]:
        """Calls ``listener(token, record)`` at each sign-in and sign-out. Returns how to stop."""
        self._listeners.append(listener)
        listening = True

        def stop() -> None:
            nonlocal listening
            if listening:
                listening = False
                self._listeners.remove(listener)

        return stop
