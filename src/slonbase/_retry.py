"""When to try a read again. Nothing here is public."""

from __future__ import annotations

import time
from email.utils import parsedate_to_datetime

import httpx

from ._errors import SlonbaseError

BUSY = (429, 502, 503, 504)
FIRST_RETRY = 0.3
MAX_RETRY = 20.0
"""A server that asks to wait for longer isn't asked again."""


def retry_delay(error: SlonbaseError, attempt: int) -> float | None:
    """How many seconds to wait at most, or ``None`` when trying again wouldn't help."""
    if error.status == 0:
        # (one that took too long would only add to what the server has to do)
        cause = error.__cause__
        if not isinstance(cause, httpx.TransportError) or isinstance(cause, httpx.ReadTimeout):
            return None
    elif error.status not in BUSY:
        return None
    asked = seconds(error._retry_after)
    # (twice, since between half and all of it is waited)
    delay = max(FIRST_RETRY * 2**attempt, asked * 2)
    return delay if asked <= MAX_RETRY else None


def seconds(value: str) -> float:
    if value.strip().isdecimal():
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return 0.0
