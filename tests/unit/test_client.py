import base64
import contextlib
import io
import itertools
import json
import os
import pickle
import re
import socket
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, make_server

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
    assert sb.filter("{:raw}", raw=[1, 'a"']) == r"""'[1,"a\\""]'"""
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

    ``every``: every backslash starts an escape; if not, as up to slonbase 2.8.3, only one before
    the quote.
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
                assert read == text or ("\\" in text and not every), text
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


# --- addresses, retries and pages ----------------------------------------------------------------


def test_an_id_cannot_lead_to_another_address():
    sb, requests = mocked({})
    posts = sb.collection("posts")
    record = {"id": "..", "collectionId": "c"}
    for id in ("..", ".", ""):
        for call in (
            lambda id=id: posts.get_one(id),
            lambda id=id: posts.update(id, {"listRule": ""}),
            lambda id=id: posts.delete(id),
            lambda id=id: posts.revoke_tokens(id),
            lambda id=id: posts.impersonate(id),
            lambda id=id: sb.collections.delete(id),
            lambda id=id: sb.collections.truncate(id),
            lambda id=id: sb.backups.restore(id),
            lambda id=id: sb.admin.projects.delete(id),
            lambda id=id: sb.create_batch().collection("posts").delete(id),
            lambda: sb.files.get_url(record, "a.png"),
        ):
            with pytest.raises(SlonbaseError) as error:
                call()
            assert error.value.status == 404
    with pytest.raises(SlonbaseError):
        sb.collection("..")
    for path in ("/my/../x", "/my/%2e%2E/x", "/my/./x", "..", "/a/..\\b", "/a/.\t./b", "/a/..?x=1", "/a/.. "):
        with pytest.raises(SlonbaseError) as error:
            sb.send(path)
        assert error.value.status == 404, path
    assert requests == []
    for path in ("/a/...", "/a/..b", "/a?x=/../", "/a/.well-known"):
        sb.send(path)
    posts.get_one("%2e%2e")
    assert requests[-1].url.raw_path.endswith(b"/records/%252e%252e")


@pytest.fixture
def waits(monkeypatch):
    waited = []
    monkeypatch.setattr("slonbase._sync.client.sleep", waited.append)
    return waited


def test_reads_are_tried_again_and_writes_never(waits):
    def failing(failure):
        answers = iter([failure, httpx.Response(200, json={"ok": True})])

        def answer(_):
            result = next(answers)
            if isinstance(result, Exception):
                raise result
            return result

        return mocked(answer)

    for failure in (*(httpx.Response(status) for status in (429, 502, 503, 504)), httpx.ConnectError("down")):
        sb, requests = failing(failure)
        assert sb.send("/x") == {"ok": True}
        assert len(requests) == 2
        for method in ("POST", "PATCH", "PUT", "DELETE"):
            sb, requests = failing(failure)
            with pytest.raises(SlonbaseError):
                sb.send("/x", method=method)
            assert len(requests) == 1
    assert len(waits) == 5

    for failure, count in (
        (httpx.Response(400), 1),
        (httpx.Response(500), 1),
        (httpx.Response(503), 3),
        (httpx.Response(503, headers={"retry-after": "120"}), 1),
        (httpx.ReadTimeout("too long"), 1),
    ):
        sb, requests = mocked(lambda _, failure=failure: failing_with(failure))
        with pytest.raises(SlonbaseError):
            sb.send("/x")
        assert len(requests) == count, failure
        with pytest.raises(SlonbaseError):
            sb.with_options(retries=0).send("/x")
        assert len(requests) == count + 1


def failing_with(result):
    if isinstance(result, Exception):
        raise result
    return httpx.Response(result.status_code, headers=result.headers)


def test_the_server_says_how_long_to_wait(waits):
    later = (datetime.now(timezone.utc) + timedelta(seconds=9)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    for value, least, most in (("5", 5, 10), (later, 7, 18), ("soon", 0.15, 0.3)):
        waits.clear()
        sb, _ = mocked(httpx.Response(429, headers={"retry-after": value}))
        with pytest.raises(SlonbaseError):
            sb.with_options(retries=1).send("/x")
        assert len(waits) == 1
        assert least <= waits[0] <= most


def test_lists_by_cursor():
    pages = {"": (["a", "b"], "c1"), "c1": (["c"], "c2"), "c2": (["d"], "")}

    def answer(request):
        # (a page may be short before the end)
        ids, cursor = pages[request.url.params["cursor"]]
        return {**EMPTY, "perPage": 2, "items": [{"id": id} for id in ids], "cursor": cursor}

    sb, requests = mocked(answer)
    assert [r.id for r in sb.collection("posts").get_full_list()] == ["a", "b", "c", "d"]
    requests.clear()
    records = sb.collection("posts").iterate(batch=2, sort="-created")
    assert [next(records).id for _ in range(3)] == ["a", "b", "c"]
    assert len(requests) == 2, "pages are asked for as they are needed"
    assert sb.collection("posts").get_list(cursor="").cursor == "c1"
    with pytest.raises(ValueError, match="batch"):
        next(sb.collection("posts").iterate(batch=0))

    # an order without cursors goes by pages
    def random(request):
        if "cursor" in request.url.params:
            return httpx.Response(400, json={"message": "A cursor can't page a random order."})
        return {**EMPTY, "perPage": 2, "items": [{"id": "1"}] * (3 - int(request.url.params["page"]))}

    sb, requests = mocked(random)
    assert len(sb.collection("posts").get_full_list(sort="@random")) == 3
    assert len(requests) == 3


def test_answers_that_are_not_json(tmp_path):
    record = {"id": "r", "collectionId": "c"}
    sb, requests = mocked(httpx.Response(200, content=b"a,b"))
    assert sb.request("/report", query={"year": 2030}).text == "a,b"
    sb.files.save(record, "a.csv", tmp_path / "a.csv", token="t")
    assert (tmp_path / "a.csv").read_bytes() == b"a,b"
    assert requests[-1].url.params["token"] == "t"

    def cut():
        yield b"a"
        raise httpx.ReadError("cut")

    sb, _ = mocked(httpx.Response(200, content=cut()))
    with pytest.raises(SlonbaseError, match="cut"):
        sb.files.save(record, "a.csv", str(tmp_path / "b.csv"))
    assert [path.name for path in tmp_path.iterdir()] == ["a.csv"], "half a file isn't left behind"

    # a new file follows the umask, a new backup is private, and a file keeps its mode
    sb, _ = mocked(lambda _: httpx.Response(200, json={"token": "t"}))
    for save, name, mode in (
        (lambda path: sb.files.save(record, "a.csv", path), "a.csv", 0o640),
        (lambda path: sb.backups.save("b.zip", path), "b.zip", 0o600),
        (lambda path: sb.backups.save("b.zip", path), "a.csv", 0o640),
    ):
        (tmp_path / "a.csv").chmod(0o640)
        save(tmp_path / name)
        assert (tmp_path / name).stat().st_mode & 0o777 == mode
    (tmp_path / "b.zip").unlink()

    # a link stays a link, and what isn't a file isn't replaced by one
    sb, requests = mocked(httpx.Response(200, content=b"new"))
    (tmp_path / "link").symlink_to(tmp_path / "a.csv")
    sb.files.save(record, "a.csv", tmp_path / "link")
    assert (tmp_path / "link").is_symlink()
    assert (tmp_path / "a.csv").read_bytes() == b"new"
    requests.clear()
    os.mkfifo(tmp_path / "pipe")
    for place in (tmp_path, tmp_path / "pipe"):
        with pytest.raises(ValueError, match="isn't a file"):
            sb.files.save(record, "a.csv", place)
    assert (tmp_path / "pipe").is_fifo()
    assert requests == []


def test_another_sign_in_replaces_a_header():
    sb, requests = mocked({"token": "ann", "record": {"id": "a"}}, headers={"authorization": "sb_key", "X-App": "x"})
    sb.collection("users").impersonate("a").send("/x")
    assert [r.headers["authorization"] for r in requests] == ["sb_key", "ann"]
    assert requests[1].headers["x-app"] == "x"


def test_a_new_member_never_gets_more_rights_than_asked_for():
    for version, count in (("2.8.2", 1), ("1.9.9", 1), ("", 1), ("2.8.3", 2), ("2.10.0", 2), ("3.0.0-rc.1", 2)):
        sb, requests = mocked({"version": version, "id": "ann"})
        if count == 1:
            # (the server would make an owner)
            with pytest.raises(RuntimeError, match=r"2\.8\.3"):
                sb.admin.team.add_member("a@b.co", "p", "viewer")
        else:
            assert sb.admin.team.add_member("a@b.co", "p", "viewer")["id"] == "ann"
            assert requests[1].url.params["role"] == "viewer"
        assert len(requests) == count, version


def test_clients_that_share_connections_share_no_cookies():
    def answer(environ, start):
        start("200 OK", [("Set-Cookie", "session=ann; Path=/"), ("Content-Type", "application/json")])
        return [json.dumps({"cookie": environ.get("HTTP_COOKIE")}).encode()]

    with make_server("127.0.0.1", 0, answer, handler_class=QuietHandler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with Slonbase(f"http://127.0.0.1:{server.server_port}") as sb:
            sb.send("/")
            assert sb.with_options(auth_store=AuthStore("sb_other")).send("/") == {"cookie": None}
        server.shutdown()


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *_):
        pass


def test_there_is_a_method_for_every_endpoint(tmp_path):
    """tests/unit/endpoints.txt has the endpoints of the API reference."""
    lines = (Path(__file__).parent / "endpoints.txt").read_text().splitlines()
    wanted = [line for line in lines if line and not line.startswith("#")]

    def answer(request):
        if request.url.path.endswith("/api/realtime") and request.method == "GET":
            return httpx.Response(200, content=iter([b'event: PB_CONNECT\ndata: {"clientId":"c1"}\n\n']))
        if request.url.path.endswith("/import") and request.method == "POST":
            return {"imported": 0, "failed": 0, "errors": []}
        return {**EMPTY, "token": "t", "record": {"id": "x"}, "otpId": "x", "secret": "x"}

    sb, requests = mocked(answer)
    c, admin = sb.collection("ID"), sb.admin
    file = FileUpload("a", b"")
    record = {"id": "ID", "collectionId": "ID"}
    for call, *args in [
        (c.get_list,), (c.get_one, "ID"), (c.create, {}), (c.update, "ID", {}), (c.upsert, {}), (c.delete, "ID"),
        (c.aggregate,), (c.get_history, "ID"), (c.import_records, []), (c.refresh,), (c.revoke_tokens, "ID"),
        (c.list_auth_methods,), (c.auth_with_password, "a", "b"), (c.auth_with_otp, "a", "b"),
        (c.auth_with_oauth2_code, "a", "b", "c", "d"), (c.auth_refresh,), (c.request_otp, "a"), (c.impersonate, "ID"),
        (c.request_verification, "a"), (c.confirm_verification, "a"), (c.request_password_reset, "a"),
        (c.confirm_password_reset, "a", "b", "b"), (c.request_email_change, "a"), (c.confirm_email_change, "a", "b"),
        (sb.create_batch().send,), (sb.files.get_token,), (sb.files.download, record, "ID"),
        (sb.collections.get_list,), (sb.collections.get_one, "ID"), (sb.collections.create, {}),
        (sb.collections.update, "ID", {}), (sb.collections.delete, "ID"), (sb.collections.truncate, "ID"),
        (sb.collections.import_collections, []), (sb.collections.get_scaffolds,),
        (sb.collections.get_oauth2_providers,),
        (sb.collections.dry_run_view, "a"), (sb.collections.get_counts,), (sb.collections.get_time_series,),
        (sb.settings.get_all,), (sb.settings.update, {}), (sb.settings.test_s3,),
        (sb.settings.test_email, "a", "b", "c"),
        (sb.settings.generate_apple_client_secret, "a", "b", "c", "d", 1), (sb.settings.preview_mail, {}),
        (sb.settings.explain_rate_limits, "GET", "/"), (sb.logs.get_list,), (sb.logs.get_one, "ID"),
        (sb.logs.get_stats,),
        (sb.logs.truncate,), (sb.backups.get_full_list,), (sb.backups.create,), (sb.backups.upload, file),
        (sb.backups.restore, "ID"), (sb.backups.delete, "ID"), (sb.crons.get_full_list,), (sb.crons.run, "ID"),
        (sb.sql.run, "a"), (sb.sql.get_status,), (sb.health.check,), (admin.projects.get_full_list,),
        (admin.projects.create, "a"), (admin.projects.get_one, "ID"), (lambda: admin.projects.update("ID", hosts=[]),),
        (admin.projects.delete, "ID"), (admin.projects.restart, "ID"), (admin.projects.get_settings, "ID"),
        (admin.projects.update_settings, "ID", {}), (admin.projects.get_overview,), (admin.team.get_all,),
        (admin.team.get_me,), (admin.team.set_role, "ID", "viewer"), (admin.team.create_key, "a"),
        (admin.team.delete_key, "ID"), (admin.automations.get_full_list,), (admin.automations.create, {}),
        (admin.automations.update, "ID", {}), (admin.automations.delete, "ID"), (admin.automations.run, "ID"),
        (admin.automations.preview, {}), (admin.jobs.get_runs,), (admin.templates.get_full_list,),
        (admin.templates.create, {}), (admin.templates.update, "ID", {}), (admin.templates.delete, "ID"),
        (admin.templates.preview, "a", "b"), (admin.templates.test, "ID", "a"), (admin.templates.send, "ID", "a"),
        (admin.branding.get_full_list,), (admin.branding.upload, file), (admin.branding.rename, "ID", "a"),
        (admin.branding.delete, "ID"), (lambda: sb.send(admin.branding.get_url("ID").split("/p/blog")[1]),),
        (admin.extensions.get_all,), (admin.extensions.get_settings,), (admin.extensions.update_settings, "ID", {}),
        (admin.system.get_status,), (admin.system.get_warnings,), (admin.system.get_storage,),
        (admin.system.clear_thumbs,),
        (lambda: c.subscribe().__enter__().close(),),
        (lambda: sb.backups.save("ID", tmp_path / "b.zip"),),
    ]:  # fmt: skip
        # (the address is what counts here)
        with contextlib.suppress(OSError, SlonbaseError):
            call(*args)

    seen = {f"{request.method} {request.url.path.removeprefix('/p/blog')}" for request in requests}
    assert [line for line in wanted if re.sub(r"\{\w+\}", "ID", line) not in seen] == []
