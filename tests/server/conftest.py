import os
import uuid

import pytest

from slonbase import Slonbase

URL = os.environ["TEST_URL"]
RULES = ["listRule", "viewRule", "createRule", "updateRule", "deleteRule"]


@pytest.fixture(scope="session")
def root():
    with Slonbase(URL) as sb:
        sb.collection("_superusers").auth_with_password(os.environ["TEST_EMAIL"], os.environ["TEST_PASSWORD"])
        sb.settings.update({"rateLimits": {"enabled": False}, "batch": {"enabled": True}})
        yield sb


@pytest.fixture
def sb():
    with Slonbase(URL) as sb:
        yield sb


@pytest.fixture
def make(root):
    """Makes a collection that anyone may use, for the length of a test."""
    names = []

    def make(prefix, fields, *, index=None, **more):
        name = f"{prefix}_{uuid.uuid4().hex[:6]}"
        body = {"name": name, "type": "base", "fields": fields, **dict.fromkeys(RULES, ""), **more}
        if index:
            body["indexes"] = [index.format(name=name)]
        if body["type"] == "view":
            for rule in RULES[2:]:
                del body[rule]
        root.collections.create(body)
        names.append(name)
        return name

    yield make
    for name in reversed(names):
        root.collections.delete(name)
