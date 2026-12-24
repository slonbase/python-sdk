import base64
import io
import itertools
import json
import pickle
import socket
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest

from slonbase import AuthStore, FileUpload, Record, Slonbase, SlonbaseError


def token(**payload):
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256'})}.{part(payload)}.signature"


def mocked(answer=None, **options):
    """A client whose requests go to ``answer(request)``, and the list of them."""
    requests = []

    def handle(request):
        request.read()
        requests.append(request)
        result = answer(request) if callable(answer) else answer
        return result if isinstance(result, httpx.Response) else httpx.Response(200, json=result)

    http = httpx.Client(transport=httpx.MockTransport(handle))
    return Slonbase("https://app.test/p/blog/", http_client=http, **options), requests


EMPTY = {"items": [], "page": 1, "perPage": 30, "totalItems": 0, "totalPages": 0}


def test_addresses_queries_and_headers():
    sb, requests = mocked(EMPTY, token="sb_key", headers={"X-A": "1"}, query={"always": True})
    sb.collection("my posts/x").get_list(2, 5, sort=["-created", "title"], filter="a = 'ü&'", skip_total=True)
    request = requests[0]
    assert request.url.raw_path.startswith(b"/p/blog/api/collections/my%20posts%2Fx/records?")
    assert dict(request.url.params) == {
        "always": "true", "page": "2", "perPage": "5", "sort": "-created,title", "filter": "a = 'ü&'",
        "skipTotal": "true",
    }  # fmt: skip
    assert request.headers["authorization"] == "sb_key"
    assert request.headers["x-a"] == "1"
    assert request.headers["accept-language"] == "en-US"
    assert "content-type" not in request.headers


def test_with_options_shares_the_sign_in():
    sb, requests = mocked(EMPTY)
    other = sb.with_options(headers={"X-B": "2"}, timeout=None, lang="fr")
    sb.auth_store.save("sb_later")
    other.collection("posts").get_list()
    assert requests[0].headers["authorization"] == "sb_later"
    assert requests[0].headers["x-b"] == "2"
    assert requests[0].headers["accept-language"] == "fr"
    assert requests[0].extensions["timeout"]["read"] is None
    assert sb.timeout == 30


def test_wrong_arguments():
    with pytest.raises(ValueError, match="http"):
        Slonbase("app.test")
    sb, requests = mocked()
    for call in (sb.collection("posts").get_one, sb.collection("posts").delete, sb.collections.get_one):
        with pytest.raises(SlonbaseError) as error:
            call("")
        assert error.value.status == 404
    with pytest.raises(ValueError, match="name"):
        sb.collection("")
    assert requests == []


def test_json_bodies():
    sb, requests = mocked({"id": "a"})
    sb.collection("posts").create(
        {
            "at": datetime(2030, 1, 2, 3, 4, 5, 678901, timezone(timedelta(hours=1))),
            "day": date(2030, 1, 2),
            "price": Decimal("12.30"),
            "none": None,
            "text": "ü",
        }
    )
    assert json.loads(requests[0].content) == {
        "at": "2030-01-02 02:04:05.678Z", "day": "2030-01-02 00:00:00.000Z", "price": "12.30",
        "none": None, "text": "ü",
    }  # fmt: skip
    assert requests[0].headers["content-type"] == "application/json"
    for bad, error in [
        (datetime(2030, 1, 1), ValueError),
        (float("nan"), ValueError),
        (b"x", TypeError),
        (object(), TypeError),
        ({"deep": io.BytesIO(b"x")}, TypeError),
    ]:
        with pytest.raises(error):
            sb.collection("posts").create({"x": bad})
    assert len(requests) == 1


def test_files_go_in_a_form(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"from a path")
    sb, requests = mocked({"id": "a"})
    with path.open("rb") as file:
        sb.collection("posts").create(
            {"n": 1, "tags": [], "one": path, "many": [file, FileUpload("b.png", b"png"), "kept.txt"]}
        )
        assert not file.closed
    content = requests[0].content
    assert b'name="@jsonPayload"\r\n\r\n{"n":1,"tags":[]}\r\n' in content
    assert b'name="one"; filename="a.txt"\r\nContent-Type: text/plain\r\n\r\nfrom a path' in content
    assert b'name="many"; filename="a.txt"' in content
    assert b'name="many"; filename="b.png"\r\nContent-Type: image/png\r\n\r\npng' in content
    assert b'name="many"\r\n\r\nkept.txt' in content


def test_batch():
    sb, requests = mocked([])
    batch = sb.create_batch()
    posts = batch.collection("posts")
    posts.create({"title": "a"}, expand=["author"])
    posts.update("id/1", {"files": ["kept.txt", FileUpload("b.txt", b"new")]})
    posts.upsert({"sku": 1}, on_conflict=["shop", "sku"])
    posts.delete("x")
    batch.send()
    content = requests[0].content.decode()
    payload = json.loads(content.split('name="@jsonPayload"\r\n\r\n')[1].split("\r\n--")[0])
    assert payload["requests"] == [
        {"method": "POST", "url": "/api/collections/posts/records?expand=author", "body": {"title": "a"}},
        {"method": "PATCH", "url": "/api/collections/posts/records/id%2F1", "body": {"files": ["kept.txt"]}},
        {"method": "PUT", "url": "/api/collections/posts/records?onConflict=shop%2Csku", "body": {"sku": 1}},
        {"method": "DELETE", "url": "/api/collections/posts/records/x", "body": {}},
    ]
    assert 'name="requests.1.files+"; filename="b.txt"' in content


def test_errors():
    answer = {"status": 400, "message": "Failed.", "data": {"title": {"code": "required", "message": "Blank."}, "x": 1}}
    sb, _ = mocked(httpx.Response(400, json=answer))
    with pytest.raises(SlonbaseError) as caught:
        sb.collection("posts").create({})
    error = caught.value
    assert (error.status, error.message, error.response) == (400, "Failed.", answer)
    assert error.field_errors == {"title": ("required", "Blank.")}
    assert str(error) == "[400] Failed. (title: Blank.)"
    assert pickle.loads(pickle.dumps(error)).response == answer

    sb, _ = mocked(httpx.Response(502, text="<html>"))
    with pytest.raises(SlonbaseError, match="status 502"):
        sb.health.check()
    sb, _ = mocked(httpx.Response(301, headers={"location": "https://new.test/"}))
    with pytest.raises(SlonbaseError, match=r"https://new\.test/"):
        sb.health.check()

    def fail(_):
        raise httpx.ConnectError("no route")

    sb, _ = mocked(fail)
    with pytest.raises(SlonbaseError, match="no route") as caught:
        sb.health.check()
    assert caught.value.status == 0
    assert isinstance(caught.value.__cause__, httpx.ConnectError)


def test_a_timeout():
    with socket.create_server(("127.0.0.1", 0)) as silent:
        sb = Slonbase(f"http://127.0.0.1:{silent.getsockname()[1]}", timeout=0.2)
        with sb, pytest.raises(SlonbaseError, match="time") as error:
            sb.health.check()
    assert error.value.status == 0
    assert isinstance(error.value.__cause__, httpx.TimeoutException)


def test_a_refused_key_stays_so_that_later_requests_are_not_a_guest():
    sb, _ = mocked(httpx.Response(401, json={"message": "no"}), token="sb_key")
    with pytest.raises(SlonbaseError):
        sb.collection("posts").get_list()
    assert sb.auth_store.token == "sb_key"


def test_records():
    data = {"id": "a", "title": "t", "expand": {"author": {"id": "b", "name": "Ann"}, "tags": [{"id": "c"}]}}
    sb, _ = mocked(data)
    post = sb.collection("posts").get_one("a")
    assert post == data
    assert post.title == post["title"] == "t"
    assert post.expand.author.name == "Ann"
    assert post.expand.tags[0].id == "c"
    post.title = "new"
    assert post["title"] == "new"
    assert not hasattr(post, "missing")
    copied = pickle.loads(pickle.dumps(post))
    assert copied == post
    assert type(copied) is Record


def test_get_full_list_asks_until_there_is_no_more():
    def answer(request):
        page = int(request.url.params["page"])
        # (the server gives 2 at a time, whatever was asked for)
        items = [[{"id": "1"}, {"id": "2"}], [{"id": "3"}]][page - 1]
        return {"items": items, "page": page, "perPage": 2, "totalItems": -1, "totalPages": -1}

    sb, requests = mocked(answer)
    assert [r.id for r in sb.collection("posts").get_full_list(sort="id")] == ["1", "2", "3"]
    assert requests[1].url.params["skipTotal"] == "true"


def test_get_first_list_item():
    sb, _ = mocked(EMPTY)
    with pytest.raises(SlonbaseError) as error:
        sb.collection("posts").get_first_list_item("a = 1")
    assert error.value.status == 404


# --- filters -----------------------------------------------------------------------------------


def test_filter():
    sb, _ = mocked()
    assert (
        sb.filter("a = {:a} && b = {:b} && c = {:c} && d = {:d}", a="{:b}", b=True, c=None, d=1.5)
        == "a = '{:b}' && b = true && c = null && d = 1.5"
    )
    assert sb.filter("a = {:my key}", {"my key": "it's"}) == 'a = "it\'s"'
    assert sb.filter("{:raw}", raw=[1, 'a"']) == r"""'[1,"a\""]'"""
    for value, text in [
        (1e-7, "0.0000001"),
        (1e21, "1000000000000000000000"),
        (-0.5, "-0.5"),
        (2**53, "'9007199254740992'"),
        (Decimal("1E+3"), "'1000'"),
        (datetime(2030, 1, 1, tzinfo=timezone.utc), "'2030-01-01 00:00:00.000Z'"),
    ]:
        assert sb.filter("{:v}", v=value) == text
    with pytest.raises(KeyError):
        sb.filter("a = {:a}", b=1)
    for bad in ["ends with \\", float("inf"), datetime(2030, 1, 1)]:
        with pytest.raises(ValueError):
            sb.filter("a = {:a}", a=bad)


def read_text(text, every):
    """Reads the text at the start of a filter, and returns it with what follows.

    ``every``: every backslash starts an escape; if not, only one before the quote.
    """
    mark, result, i = text[0], "", 1
    escapes = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"'}
    while text[i] != mark:
        if text[i] == "\\" and (every or text[i + 1] == mark):
            i += 1
            result += escapes.get(text[i], "\\" + text[i])
        else:
            result += text[i]
        i += 1
    return result, text[i + 1 :]


def test_no_text_gets_out_of_its_quotes():
    sb, _ = mocked()
    checked = 0
    for length in range(1, 8):
        for parts in itertools.product("\\'\"n", repeat=length):
            text = "".join(parts)
            if text.endswith("\\"):
                continue
            written = sb.filter("{:t} && b", t=text)
            for every in (False, True):
                read, rest = read_text(written, every)
                assert rest == " && b", text
                assert "\\" in text or read == text
            checked += 1
    assert checked > 10_000


# --- slonbase's own ----------------------------------------------------------------------------


def test_search_and_nearest():
    sb, requests = mocked(EMPTY)
    posts = sb.collection("posts")
    posts.search("it's \\", ["title", "body"], per_page=5)
    posts.search("x", "title", filter="a = 1 || b = 2 // either", sort="-created")
    params = [request.url.params for request in requests]
    assert params[0]["filter"] == "fts('title,body', \"it's  \") = true"
    assert params[0]["sort"] == "-@rank"
    assert params[1]["filter"] == "fts('title', 'x') = true && (a = 1 || b = 2 // either\n)"
    assert params[1]["sort"] == "-created"
    with pytest.raises(ValueError):
        posts.search("x", [])

    requests.clear()
    posts.nearest("v", iter([0.1, 1 / 3, 1e-9]))
    posts.nearest("loc", {"lon": 23.3219012345, "lat": 42.69}, sort="name")
    posts.nearest("loc", (1, 2))
    assert [request.url.params["sort"] for request in requests] == [
        "@nearest(v,[0.1,0.333333333,0.000000001])",
        "@nearest(loc,[23.3219012345,42.69]),name",
        "@nearest(loc,[1.0,2.0])",
    ]
    for bad in [[], [float("nan"), 1]]:
        with pytest.raises(ValueError):
            posts.nearest("v", bad)


def test_import_records(tmp_path):
    sb, requests = mocked({"imported": 1, "failed": 0, "errors": []})
    posts = sb.collection("posts")
    posts.import_records({"n": n} for n in range(3))
    assert requests[0].content == b'{"n":0}\n{"n":1}\n{"n":2}\n'
    assert requests[0].headers["content-type"] == "application/x-ndjson"
    assert dict(requests[0].url.params) == {"format": "ndjson"}
    path = tmp_path / "x.csv"
    path.write_bytes(b"n\n1\n")
    for data in ["n\n1\n", b"n\n1\n", path, io.BytesIO(b"n\n1\n"), io.StringIO("n\n1\n")]:
        posts.import_records(data, format="csv", atomic=True)
        assert requests[-1].content == b"n\n1\n"
        assert requests[-1].headers["content-type"] == "text/csv"
        assert dict(requests[-1].url.params) == {"format": "csv", "atomic": "true"}
    assert requests[-1].extensions["timeout"]["read"] is None
    with pytest.raises(ValueError):
        posts.import_records("n\n1\n")


# --- the sign-in -------------------------------------------------------------------------------


def test_auth_store():
    store = AuthStore()
    seen = []
    stop = store.on_change(lambda *change: seen.append(change))
    assert not store.is_valid
    ann = Record(id="u1")
    store.save(token(id="u1", type="auth", collectionId="x", exp=time.time() + 60), ann)
    assert store.is_valid
    assert not store.is_superuser
    assert store.token not in repr(store)
    stop()
    store.save(token(id="u1", type="auth", collectionId="pbc_3142635823", exp=time.time() - 1))
    assert not store.is_valid
    assert store.is_superuser
    store.save("sb_key")
    assert store.is_valid
    assert store.is_superuser
    store.save("not a token")
    assert not store.is_valid
    assert [record for _, record in seen] == [ann]


def test_the_stored_record_follows_its_changes():
    sb, _ = mocked(lambda request: httpx.Response(204) if request.method == "DELETE" else {"id": "u1", "name": "new"})
    signed_in = Record(id="u1", collectionId="c1", collectionName="users", name="old", x=1)
    sb.auth_store.save("t", signed_in)
    sb.collection("posts").update("u1", {"name": "new"})
    assert sb.auth_store.record.name == "old"
    sb.collection("users").update("u1", {"name": "new"})
    assert sb.auth_store.record == {**signed_in, "name": "new"}
    sb.collection("users").delete("u2")
    assert sb.auth_store.token
    sb.collection("users").delete("u1")
    assert sb.auth_store.token == ""


def test_impersonate_leaves_the_own_sign_in():
    sb, _ = mocked({"token": "theirs", "record": {"id": "u1"}}, token="sb_key")
    other = sb.collection("users").impersonate("u1", 60)
    assert (other.auth_store.token, other.auth_store.record.id) == ("theirs", "u1")
    assert sb.auth_store.token == "sb_key"


def test_file_addresses():
    sb, _ = mocked()
    record = Record(id="r/1", collectionId="c")
    assert sb.files.get_url(record, "") == ""
    assert (
        sb.files.get_url(record, "a b.png", thumb="1x1", download=True)
        == "https://app.test/p/blog/api/files/c/r%2F1/a%20b.png?thumb=1x1&download=1"
    )
