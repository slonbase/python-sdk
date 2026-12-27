"""Wrong input, wrong answers and other people's data."""

import base64
import enum
import io
import json
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from test_client import EMPTY, mocked, token

from slonbase import AuthResult, AuthStore, FileUpload, Record, Slonbase, SlonbaseError

SECRET = "sb_THE_SECRET"


class Status(str, enum.Enum):
    LIVE = "live"


class Level(enum.IntEnum):
    TWO = 2


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r", "\0"])
def test_a_content_type_cannot_add_fields(end):
    sb, requests = mocked({"id": "r"})
    hostile = f'image/png{end}Content-Disposition: form-data; name="@jsonPayload"{end}{end}{{"admin":true}}'
    body = {"title": "a", "cover": FileUpload("a.png", b"x", hostile)}
    with pytest.raises(ValueError, match="content type"):
        sb.collection("posts").create(body)
    batch = sb.create_batch()
    batch.collection("posts").create(body)
    with pytest.raises(ValueError, match="content type"):
        batch.send()
    assert requests == []
    sb.collection("posts").create({"cover": FileUpload("a.txt", io.BytesIO(b"x"), "text/plain; charset=utf-8")})
    assert b"Content-Type: text/plain; charset=utf-8\r\n" in requests[0].content


@pytest.mark.parametrize("value", [SECRET + "\n", " " + SECRET, SECRET + "\r\nX: 1", SECRET + "ü", SECRET + "\0"])
def test_a_header_that_cannot_be_sent_is_not_shown(value):
    sb, requests = mocked(EMPTY, token=value)
    other, _ = mocked(EMPTY, headers={"X-Key": value})
    for client in (sb, other):
        with pytest.raises(SlonbaseError) as caught:
            client.collection("posts").get_list()
        error = caught.value
        shown = f"{error} {error!r} {error.__cause__!r}"
        assert SECRET not in shown
        assert "header" in shown
        assert error.status == 0
    assert requests == []


def test_a_header_is_replaced_in_any_case():
    sb, requests = mocked(EMPTY, headers={"Authorization": "admin", "X-Tenant": "a"})
    sb.with_options(headers={"authorization": "user", "x-tenant": "b"}).collection("posts").get_list()
    assert requests[0].headers.get_list("authorization") == ["user"]
    assert requests[0].headers.get_list("x-tenant") == ["b"]


def test_an_enum_is_its_value():
    sb, requests = mocked(EMPTY)
    assert sb.filter("status = {:s} && level = {:l}", s=Status.LIVE, l=Level.TWO) == "status = 'live' && level = 2"
    sb.send("/x", query={"status": Status.LIVE, "level": Level.TWO})
    assert requests[0].url.query == b"status=live&level=2"


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_write_is_not_redirected(status):
    seen = []

    def handle(request):
        seen.append((request.method, request.url.host))
        if request.url.host == "app.test":
            return httpx.Response(status, headers={"Location": "https://other.test/x"})
        return httpx.Response(200, json=EMPTY)

    http = httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)
    sb = Slonbase("https://app.test", http_client=http)
    with pytest.raises(SlonbaseError, match=r"redirects to .*other\.test"):
        sb.collection("users").auth_with_password("a", "secret")
    assert seen == [("POST", "app.test")]
    assert sb.collection("posts").get_list().items == [], "a read may be"


PAGE = httpx.Response(200, text="<!doctype html><title>Sign in to the Wi-Fi</title>")


@pytest.mark.parametrize("answer", [PAGE, httpx.Response(200, content=b'{"id": "r'), httpx.Response(200, json=["a"])])
def test_another_page_is_no_success(answer, tmp_path):
    sb, _ = mocked(lambda _: httpx.Response(200, content=answer.content), token="t")
    c = sb.collection("posts")
    batch = sb.create_batch()
    batch.collection("posts").create({})
    calls = [
        c.get_list, c.get_full_list, lambda: c.get_one("r"), lambda: c.create({}), lambda: c.update("r", {}),
        lambda: c.upsert({}), c.aggregate, lambda: c.get_history("r"), lambda: c.import_records([{}]),
        lambda: c.auth_with_password("a", "b"), c.auth_refresh, lambda: c.request_otp("a"),
        lambda: c.impersonate("r"), c.list_auth_methods, sb.files.get_token, sb.health.check,
        sb.settings.get_all, lambda: sb.settings.update({}), lambda: sb.collections.create({}),
        lambda: sb.collections.get_one("a"), sb.logs.get_list, lambda: sb.sql.run("select 1"),
        lambda: sb.backups.save("a.zip", tmp_path / "a.zip"),
    ]  # fmt: skip
    if not answer.content.startswith(b"["):
        calls += [
            batch.send, lambda: c.delete("r"), c.refresh, lambda: c.request_password_reset("a"),
            sb.backups.get_full_list, sb.crons.get_full_list, sb.admin.system.get_status,
            lambda: sb.admin.projects.delete("a"),
        ]  # fmt: skip
    for call in calls:
        with pytest.raises(SlonbaseError, match="Is the address right") as caught:
            call()
        assert caught.value.status == 200
        assert caught.value.url.startswith("https://app.test/p/blog/api/")
    assert sb.auth_store.token == "t", "the sign-in is kept"
    assert sb.send("/x") in (None, ["a"]), "send() takes any answer"


def test_answers_nested_too_deep_and_odd_dates():
    deep = b"[" * 200_000
    sb, _ = mocked(httpx.Response(200, content=deep))
    with pytest.raises(SlonbaseError):
        sb.health.check()
    sb, _ = mocked(httpx.Response(503, content=deep, headers={"Retry-After": f"Mon, 01 Jan {'9' * 20} 00:00:00"}))
    sb.retries = 0
    with pytest.raises(SlonbaseError) as caught:
        sb.health.check()
    assert caught.value.status == 503
    assert not AuthStore(f"a.{base64.urlsafe_b64encode(deep).decode()}.c").is_valid


def test_no_retries():
    sb, requests = mocked(httpx.Response(503), retries=-1)
    with pytest.raises(SlonbaseError):
        sb.health.check()
    assert len(requests) == 1


@pytest.mark.parametrize(
    "address", ["https://ann:pw@app.test", "https://app.test?x=1", "https://app.test/#a", "https://"]
)
def test_addresses_that_cannot_work(address):
    with pytest.raises(ValueError) as caught:
        Slonbase(address)
    assert "pw" not in str(caught.value)


def test_the_sign_in_is_not_shown_and_its_store_not_lost():
    sb, _ = mocked({"token": SECRET, "record": {"id": "u", "collectionId": "c", "collectionName": "users"}})
    result = sb.collection("users").auth_with_password("a", "b")
    assert SECRET not in repr(result)
    assert result.token == SECRET

    class Store(AuthStore):
        def __len__(self):
            return 0

    store = Store("own")
    assert Slonbase("https://app.test", auth_store=store).auth_store is store
    assert sb.with_options(auth_store=store).auth_store is store

    calls = []

    def listener(*_):
        calls.append(1)

    stop = store.on_change(listener)
    store.on_change(listener)
    stop()
    stop()
    store.clear()
    assert calls == [1], "the other one still listens"


@pytest.mark.parametrize("fields", ["id,email", "record.id", ["token"], "*", "record.email:excerpt(3)"])
def test_the_fields_of_a_sign_in(fields):
    def answer(request):
        names = request.url.params["fields"].split(",")
        whole = {"token": "t", "record": {"id": "u"}}
        return {k: v for k, v in whole.items() if "*" in names or any(n.split(".")[0] == k for n in names)}

    sb, _ = mocked(answer)
    assert sb.collection("users").auth_with_password("a", "b", fields=fields).token == "t"


def signed_in(answer):
    sb, requests = mocked(answer)
    own = {"id": "u", "collectionId": "c", "collectionName": "Users", "name": "old"}
    sb.auth_store.save(token(id="u", collectionId="c"), sb.collection("x").create({}).__class__(own))
    requests.clear()
    return sb


def test_the_own_record_in_other_cases():
    sb = signed_in({"name": "new"})
    sb.collection("Users").upsert({"id": "u", "name": "new"}, fields="name")
    assert sb.auth_store.record.name == "new"
    sb = signed_in({"name": "new"})
    sb.collection("users").update("u", {"name": "new"})
    assert sb.auth_store.record.name == "new"
    sb.collection("USERS").delete("u")
    assert sb.auth_store.token == ""
    sb = signed_in({})
    sb.collection("Users").confirm_password_reset(token(id="other", collectionId="c"), "a", "a")
    assert sb.auth_store.token
    sb.collection("Users").confirm_password_reset(token(id="u", collectionId="c"), "a", "a")
    assert sb.auth_store.token == ""


def test_a_renewal_does_not_undo_a_sign_out():
    def answer(_):
        meanwhile()
        return {"token": "new", "record": {"id": "u"}}

    sb, _ = mocked(answer, token="old")
    meanwhile = sb.auth_store.clear
    assert sb.collection("users").auth_refresh().token == "new"
    assert sb.auth_store.token == ""
    sb.collection("users").auth_with_password("a", "b")
    assert sb.auth_store.token == "new", "a sign-in counts"
    meanwhile = lambda: None  # noqa: E731
    sb.auth_store.save("old")
    sb.collection("users").auth_refresh()
    assert sb.auth_store.token == "new"


def test_errors_have_no_file_token():
    sb, _ = mocked(httpx.Response(404, json={}))
    with pytest.raises(SlonbaseError) as caught:
        sb.files.download({"id": "r", "collectionId": "c"}, "a.txt", token=SECRET, thumb="1x1")
    assert caught.value.url.endswith("/api/files/c/r/a.txt?thumb=1x1&token=***")
    assert SECRET not in str(caught.value.args)


def pages(total, *, cursor=None):
    """A server with so many records, which refuses a cursor for `@` orders."""

    def answer(request):
        asked = request.url.params
        if cursor is None and "cursor" in asked and "@" in asked.get("sort", ""):
            return httpx.Response(400, json={"message": "no cursor", "data": {}})
        page, size = int(asked["page"]), int(asked["perPage"])
        ids = range(total)[(page - 1) * size : page * size]
        result = {"items": [{"id": str(i)} for i in ids], "page": page, "perPage": size}
        if "cursor" in asked:
            result["cursor"] = cursor if cursor is not None else (str(page) if ids and ids[-1] < total - 1 else "")
        return result

    return answer


def test_random_and_nearest_give_each_record_once():
    sb, requests = mocked(pages(50))
    posts = sb.collection("posts")
    found = [record.id for record in posts.get_full_list(sort="@random", batch=10)]
    assert sorted(found) == sorted(str(i) for i in range(50))
    assert found != [str(i) for i in range(50)], "in a random order"
    assert all("sort" not in request.url.params for request in requests)

    seen = []
    for sort in ("-@random", "@random,id"):
        assert len(posts.get_full_list(sort=sort, batch=10)) == 50
    with pytest.raises(ValueError, match="@random"):
        posts.get_full_list(sort="id,@random", batch=10)
    with pytest.raises(ValueError, match="@random"):
        for record in posts.iterate(sort="@random", batch=10):
            seen.append(record)
    assert seen == [], "before any is given"
    assert len(list(posts.iterate(sort="@random", batch=50))) == 50

    requests.clear()
    assert len(posts.get_full_list(sort="@nearest(v,[1,2,3])", batch=20)) == 50
    assert {request.url.params["sort"] for request in requests[1:]} == {"@nearest(v,[1,2,3]),id"}


def test_a_server_that_goes_round_in_circles():
    sb, requests = mocked(pages(5, cursor="same"))
    with pytest.raises(SlonbaseError, match="same page twice"):
        sb.collection("posts").get_full_list()
    assert len(requests) == 2
    sb, requests = mocked({"items": [], "page": 1, "perPage": 0})
    assert sb.collections.get_full_list() == []


def test_one_text_is_a_list_of_one():
    sb, requests = mocked({"key": "k"})
    sb.admin.projects.update("shop", hosts="shop.example.com")
    sb.admin.team.create_key("CI", role="viewer", allowed_ips="10.0.0.1")
    assert json.loads(requests[0].content) == {"hosts": ["shop.example.com"]}
    assert json.loads(requests[1].content)["allowedIPs"] == ["10.0.0.1"]


def test_logs_by_cursor():
    sb, requests = mocked({**EMPTY, "cursor": ""})
    assert sb.logs.get_list(cursor="", skip_total=True).cursor == ""
    assert requests[0].url.params["cursor"] == ""
    assert requests[0].url.params["skipTotal"] == "true"
    sb.logs.get_list()
    assert "cursor" not in requests[1].url.params


def test_a_file_of_a_record_without_the_collections_id():
    sb, requests = mocked(httpx.Response(200, content=b"x"))
    record = {"id": "r", "collectionName": "posts"}
    assert sb.files.get_url(record, "a.txt") == "https://app.test/p/blog/api/files/posts/r/a.txt"
    assert sb.files.download(record, "a.txt") == b"x"
    assert requests[0].url.path == "/p/blog/api/files/posts/r/a.txt"


def test_a_host_that_can_not_be_one() -> None:
    with Slonbase("http://a..b", retries=0) as sb, pytest.raises(SlonbaseError):
        sb.health.check()


def test_a_store_with_a_token_only_is_signed_in() -> None:
    assert repr(AuthStore("a.b.c")) == "<AuthStore signed in>"
    assert repr(AuthStore()) == "<AuthStore signed out>"


def test_a_redirect_does_not_show_a_file_token() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"location": str(request.url).replace("http:", "https:")})

    http = httpx.Client(transport=httpx.MockTransport(answer))
    with pytest.raises(SlonbaseError) as raised:
        Slonbase("http://a.test", http_client=http).files.download(
            {"id": "r", "collectionId": "c"}, "a.txt", token="SECRET"
        )
    assert "https://a.test/api/files/c/r/a.txt?token=***'. Use" in str(raised.value)
    assert "SECRET" not in repr(vars(raised.value))


@pytest.mark.parametrize("times", [1, 2, 3])
def test_a_redirect_with_the_address_encoded_in_it(times: int) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        address = f"{request.url}&thumb=1x1"
        for _ in range(times):
            address = quote(address, safe="")
        return httpx.Response(302, headers={"location": f"https://login.test/?rd={address}&by=proxy"})

    http = httpx.Client(transport=httpx.MockTransport(answer))
    with pytest.raises(SlonbaseError) as raised:
        Slonbase("http://a.test", http_client=http).files.download(
            {"id": "r", "collectionId": "c"}, "a.txt", token="SECRET"
        )
    assert "SECRET" not in str(raised.value)
    assert "https://login.test/?rd=" in str(raised.value)
    assert "1x1&by=proxy" in str(raised.value), "only the token is hidden"


def test_the_repr_of_an_oauth2_sign_in() -> None:
    shown = repr(AuthResult("SECRET", Record(id="u"), {"accessToken": "SECRET"}))
    assert "SECRET" not in shown
    assert "'u'" in shown


def test_a_batch_that_is_refused_closes_its_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "a.txt"
    path.write_text("a")
    opened = []
    real = Path.open
    monkeypatch.setattr(Path, "open", lambda self, *args: opened.append(real(self, *args)) or opened[-1])
    batch = Slonbase("http://a.test", token="bad\n").create_batch()
    batch.collection("a").create({"file": path})
    with pytest.raises(SlonbaseError):
        batch.send()
    assert [file.closed for file in opened] == [True]


def test_a_listener_that_fails_keeps_no_other_from_a_sign_out() -> None:
    store = AuthStore("a.b.c")
    told = []

    def fail(*_: object) -> None:
        raise RuntimeError("a bug")

    store.on_change(fail)
    store.on_change(lambda token, _: told.append(token))
    with pytest.raises(RuntimeError):
        store.clear()
    assert told == [""]
