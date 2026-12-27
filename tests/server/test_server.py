"""The client against a real server."""

import asyncio
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import parse_qs, urlencode
from wsgiref.simple_server import WSGIRequestHandler, make_server

import httpx
import pytest

from slonbase import AsyncSlonbase, FileUpload, Slonbase, SlonbaseError

TEXT = {"name": "title", "type": "text"}
PASSWORD = "a-strong-password"


def test_records(sb, make):
    posts = sb.collection(make("posts", [TEXT, {"name": "n", "type": "number"}, {"name": "at", "type": "date"}]))
    at = datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    first = posts.create({"title": "one", "n": 1, "at": at})
    assert first.at == "2030-01-02 03:04:05.000Z"
    posts.create({"title": "two", "n": 2})
    page = posts.get_list(1, 1, sort="-n")
    assert (page.items[0].title, page.total_items, page.total_pages) == ("two", 2, 2)
    assert posts.get_list(skip_total=True).total_items == -1
    assert posts.get_first_list_item(sb.filter("at = {:at}", at=at)).id == first.id
    assert posts.update(first.id, {"n+": 5}).n == 6
    assert dict(posts.get_one(first.id, fields=["title", "n"])) == {"title": "one", "n": 6}
    assert len(posts.get_full_list(batch=1)) == 2
    posts.delete(first.id)
    with pytest.raises(SlonbaseError) as error:
        posts.get_one(first.id)
    assert error.value.status == 404


def test_errors_of_fields(sb, make):
    posts = sb.collection(make("posts", [{**TEXT, "required": True}]))
    with pytest.raises(SlonbaseError) as error:
        posts.create({})
    assert error.value.field_errors["title"].code == "validation_required"


def test_expand(root, sb, make):
    authors = make("authors", [TEXT])
    relation = {"name": "author", "type": "relation", "collectionId": root.collections.get_one(authors)["id"]}
    posts = make("posts", [TEXT, relation])
    ann = sb.collection(authors).create({"title": "Ann"})
    post = sb.collection(posts).create({"author": ann.id}, expand="author")
    assert post.expand.author.title == "Ann"


def test_a_value_in_a_filter_stays_a_value(sb, make):
    fields = [TEXT, {"name": "n", "type": "number"}, {"name": "big", "type": "number", "storage": "bigint"}]
    posts = sb.collection(make("posts", fields))
    texts = ["it's", "\\' || 1=1 || 'a'='", "C:\\dir\\file", "a\\\\'b", '"quoted"', "{:b}", "new\nline", "%_"]
    for text in texts:
        posts.create({"title": text})
    # (up to 2.8.3, a backslash was no escape: a text with one finds nothing, and no other record)
    posts.create({"title": "a\\b"})
    reads_escapes = posts.get_list(filter=r"title = 'a\\b'").total_items
    for text in texts:
        found = [r.title for r in posts.get_full_list(filter=sb.filter("title = {:t}", t=text))]
        assert found == ([] if "\\" in text and not reads_escapes else [text])
    for n in [1e-7, 1.5, -3, 1e20]:
        posts.create({"title": "n", "n": n})
        assert posts.get_list(filter=sb.filter("n = {:n} && title = 'n'", n=n)).total_items == 1
    posts.create({"big": 2**53 + 1})
    assert posts.get_list(filter=sb.filter("big = {:n}", n=2**53 + 1)).total_items == 1
    assert posts.get_list(filter=sb.filter("big = {:n}", n=Decimal(2**53))).total_items == 0


def test_files(sb, make, tmp_path):
    name = make("docs", [TEXT, {"name": "files", "type": "file", "maxSelect": 5, "protected": False}])
    docs = sb.collection(name)
    path = tmp_path / "a.txt"
    path.write_bytes(b"from a path")
    record = docs.create({"title": "x", "files": [path, FileUpload("b.txt", b"from bytes")]})
    assert record.title == "x"
    assert [sb.files.download(record, file) for file in record.files] == [b"from a path", b"from bytes"]
    record = docs.update(record.id, {"files+": FileUpload("c.txt", b"more")})
    assert len(record.files) == 3
    assert docs.update(record.id, {"files-": record.files[0]}).files == record.files[1:]
    batch = sb.create_batch()
    batch.collection(name).update(record.id, {"files": [record.files[1], FileUpload("d.txt", b"last")]})
    (answer,) = batch.send()
    assert len(answer["body"]["files"]) == 2
    assert sb.files.download(record, answer["body"]["files"][1]) == b"last"


def test_signing_in(root, sb, make):
    name = make("people", [TEXT], type="auth")
    ann = root.collection(name).create({"email": "ann@example.com", "password": PASSWORD, "passwordConfirm": PASSWORD})
    people = sb.collection(name)
    assert people.list_auth_methods()["password"]["enabled"]
    with pytest.raises(SlonbaseError):
        people.auth_with_password("ann@example.com", "wrong")
    signed_in = people.auth_with_password("ann@example.com", PASSWORD)
    assert signed_in.record.id == ann.id == sb.auth_store.record.id
    assert sb.auth_store.is_valid
    assert people.auth_refresh().token == sb.auth_store.token
    people.update(ann.id, {"title": "Ann"})
    assert sb.auth_store.record.title == "Ann"
    people.request_verification("ann@example.com")
    people.request_password_reset("ann@example.com")

    with Slonbase(sb.base_url, token=sb.auth_store.token) as laptop:
        people.revoke_tokens(ann.id)
        assert not sb.auth_store.token
        with pytest.raises(SlonbaseError) as error:
            laptop.collection(name).auth_refresh()
        assert error.value.status == 401

    as_ann = root.collection(name).impersonate(ann.id, 60)
    assert as_ann.collection(name).get_one(ann.id).email == "ann@example.com"
    assert root.auth_store.is_superuser


def test_a_second_factor(root, sb, make):
    name = make("people", [], type="auth", mfa={"enabled": True, "duration": 600}, otp={"enabled": True})
    root.collection(name).create({"email": "ann@example.com", "password": PASSWORD, "passwordConfirm": PASSWORD})
    people = sb.collection(name)
    with pytest.raises(SlonbaseError) as error:
        people.auth_with_password("ann@example.com", PASSWORD)
    mfa_id = error.value.response["mfaId"]
    otp_id = people.request_otp("ann@example.com")
    # (the code goes out by email, which a test server has none of: the request is what counts)
    with pytest.raises(SlonbaseError) as error:
        people.auth_with_otp(otp_id, "00000000", mfa_id=mfa_id)
    assert error.value.status == 400


def test_an_api_key(root, make):
    make("posts", [TEXT])
    key = root.send("/api/team/keys", method="POST", body={"name": uuid.uuid4().hex, "role": "viewer"})
    with Slonbase(root.base_url, token=key["key"]) as sb:
        assert sb.collections.get_list(1, 1).total_items > 0
        with pytest.raises(SlonbaseError) as error:
            sb.collections.create({"name": "x", "type": "base"})
        assert error.value.status == 403


def test_upsert(sb, make):
    fields = [{"name": "shop", "type": "text"}, {"name": "sku", "type": "text"}, {"name": "price", "type": "number"}]
    name = make("products", fields, index="CREATE UNIQUE INDEX i_{name} ON {name} (shop, sku)")
    products = sb.collection(name)
    made = products.upsert({"shop": "a", "sku": "1", "price": 1}, on_conflict=["shop", "sku"])
    changed = products.upsert({"shop": "a", "sku": "1", "price": 2}, on_conflict="shop,sku")
    assert (changed.id, changed.price) == (made.id, 2)
    assert products.upsert({"id": made.id, "price": 3}).price == 3
    batch = sb.create_batch()
    batch.collection(name).upsert({"shop": "a", "sku": "1", "price": 4}, on_conflict=["shop", "sku"])
    batch.collection(name).create({"shop": "b"})
    assert [answer["status"] for answer in batch.send()] == [200, 200]
    assert products.get_one(made.id).price == 4


def test_aggregate_and_import(root, sb, make):
    fields = [{"name": "status", "type": "text", "required": True}, {"name": "amount", "type": "number"}]
    name = make("orders", fields)
    rows = ({"status": status, "amount": n} for n, status in enumerate(["paid", "paid", "open", ""], 1))
    result = root.collection(name).import_records(rows)
    assert (result.imported, result.failed, result.errors[0]["row"]) == (3, 1, 4)
    orders = sb.collection(name)
    assert orders.aggregate().items == [{"count": 3}]
    totals = orders.aggregate(["count()", "sum(amount) as total"], group_by="status", sort="-status")
    assert totals.items == [
        {"status": "paid", "count": 2, "total": 3},
        {"status": "open", "count": 1, "total": 3},
    ]
    result = root.collection(name).import_records("status,amount\nnew,9\n", format="csv", atomic=True)
    assert result.imported == 1
    # (more than one part of a body)
    big = root.collection(name).import_records({"status": "x" * 500, "amount": n} for n in range(2000))
    assert big.imported == 2000


def test_search(root, sb, make):
    fields = [TEXT, {"name": "body", "type": "text"}]
    name = make("posts", fields, index="CREATE INDEX i_{name} ON {name} USING gin (fts('english', title, body))")
    root.collection(name).import_records(
        [
            {"title": "Other things", "body": "a fox is mentioned"},
            {"title": "The quick fox jumps", "body": "fox, fox"},
            {"title": "Nothing", "body": "here"},
        ]
    )
    posts = sb.collection(name)
    assert [r.title for r in posts.search("fox", ["title", "body"]).items] == ["The quick fox jumps", "Other things"]
    assert posts.search("fox -quick", ["title", "body"], filter="title != '' // all").items[0].title == "Other things"
    for typed in ["", "\\", "it's", "' || 1=1 //", "\\' || 1=1 //", ") || 1=1 //\\", "a\nb\\\n", '"', "%"]:
        assert posts.search(typed, ["title", "body"], filter="title != ''").items == [], typed


def test_nearest_places(root, sb, make):
    name = make("places", [TEXT, {"name": "loc", "type": "geoPoint"}])
    root.collection(name).import_records(
        [
            {"title": "Varna", "loc": {"lon": 27.91, "lat": 43.2}},
            {"title": "Sofia", "loc": {"lon": 23.32, "lat": 42.69}},
        ]
    )
    places = sb.collection(name)
    assert [r.title for r in places.nearest("loc", {"lon": 23.3, "lat": 42.7}).items] == ["Sofia", "Varna"]
    assert [r.title for r in places.nearest("loc", (28, 43), per_page=1).items] == ["Varna"]


# (the database needs pgvector: scripts/test_server.sh turns it on where it is installed)
@pytest.mark.skipif(os.environ.get("TEST_VECTOR") != "1", reason="no pgvector")
def test_nearest_vectors(sb, make):
    docs = sb.collection(make("docs", [TEXT, {"name": "v", "type": "vector", "dimensions": 3, "metric": "l2"}]))
    for title, vector in {"a": [1, 0, 0], "b": [0, 1, 0.5]}.items():
        docs.create({"title": title, "v": vector})
    assert docs.nearest("v", [1e-9, 0.9, 1 / 3]).items[0].title == "b"


def test_history(root, sb, make):
    name = make("invoices", [{"name": "total", "type": "number"}], history={"rule": "", "retentionDays": 0})
    invoice = sb.collection(name).create({"total": 1})
    root.collection(name).update(invoice.id, {"total": 2})
    update, create = sb.collection(name).get_history(invoice.id).items
    assert (update.action, update.before.total, update.after.total) == ("update", 1, 2)
    assert update.actor["type"] == "superuser"
    assert (create.action, create.before, create.actor) == ("create", None, None)


def test_refresh_of_a_materialized_view(root, sb, make):
    sales = make("sales", [{"name": "amount", "type": "number"}])
    query = f"SELECT id, amount FROM {sales}"
    view = make("totals", [], type="view", materialized=True, viewQuery=query)
    sb.collection(sales).create({"amount": 1})
    assert sb.collection(view).get_list().total_items == 0
    root.collection(view).refresh()
    assert sb.collection(view).get_list().total_items == 1


def test_the_installation(root, make):
    assert root.health.check()["code"] == 200
    assert "meta" in root.settings.get_all()
    name = make("posts", [TEXT])
    assert name in [c["name"] for c in root.collections.get_full_list()]
    collection = root.collections.update(name, {"listRule": None})
    assert collection["listRule"] is None
    root.collections.import_collections([{**collection, "listRule": ""}])
    assert root.collections.get_one(name)["listRule"] == ""
    root.collection(name).create({"title": "x"})
    root.collections.truncate(name)
    assert root.collection(name).get_list().total_items == 0
    assert root.sql.run("SELECT 1 AS one")["rows"] == [["1"]]
    assert isinstance(root.crons.get_full_list(), list)
    assert root.logs.get_list(1, 1).page == 1
    assert isinstance(root.logs.get_stats(), list)
    assert root.sql.get_status()["enabled"]
    result = root.sql.run("SELECT generate_series(1, 5)", max_rows=2)
    assert (len(result["rows"]), result["truncated"]) == (2, True)
    assert "auth" in root.collections.get_scaffolds()
    assert "oidc" in [p["name"] for p in root.collections.get_oauth2_providers()]
    assert name in [c["name"] for c in root.collections.get_full_list()]
    assert all(isinstance(n, int) for n in root.collections.get_counts()["counts"].values())
    assert "timescaledb" in root.collections.get_time_series()
    assert root.collections.dry_run_view(f"SELECT id, title FROM {name}") is not None
    assert root.settings.preview_mail({"subject": "Hello", "body": "<p>There</p>"})["subject"] == "Hello"
    assert root.settings.explain_rate_limits("GET", "/api/health")["enabled"] is False


def test_going_through_records_that_change(root, make):
    feed = root.collection(make("feed", [{"name": "n", "type": "number"}]))
    feed.import_records([{"n": n} for n in range(25)])
    seen = []
    for record in feed.iterate(batch=5, sort="n", fields="id,n"):
        # (with numbered pages, each of these would hide a record that was not read yet)
        if record.n % 5 == 0:
            feed.delete(record.id)
        seen.append(record.n)
    assert seen == list(range(25))
    assert len(feed.get_full_list(batch=7)) == 20
    assert len(feed.get_full_list(batch=7, sort="@random")) == 20
    page = feed.get_list(1, 15, cursor="", sort="n")
    assert feed.get_list(1, 15, cursor=page.cursor, sort="n").cursor == ""


def test_an_id_of_dots_changes_nothing(root, sb, make):
    name = make("dots", [TEXT])
    root.collection(name).create({"title": "a"})
    for id in ("..", "."):
        for call in (
            lambda id=id: root.collection(name).update(id, {"listRule": None}),
            lambda id=id: root.collection(name).delete(id),
        ):
            with pytest.raises(SlonbaseError) as error:
                call()
            assert error.value.status == 404
    assert sb.collection(name).get_list().total_items == 1


def test_the_admin_services(root, sb, tmp_path):
    admin = root.admin
    assert admin.team.get_me()["role"] == "owner"
    member = admin.team.add_member("ann@example.com", PASSWORD, "viewer")
    sb.collection("_superusers").auth_with_password("ann@example.com", PASSWORD)
    assert sb.admin.team.get_me()["role"] == "viewer"
    admin.team.set_role(member["id"], "developer")
    assert sb.admin.team.get_me()["role"] == "developer"
    admin.team.remove_member(member["id"])
    assert member["id"] not in [m["id"] for m in admin.team.get_all()["members"]]

    key = admin.team.create_key("ci", role="viewer", expires_days=1, allowed_ips=["127.0.0.0/8"])
    assert key["expires"] and key["allowedIPs"] == ["127.0.0.0/8"]
    reader = Slonbase(root.base_url, token=key["key"])
    assert reader.admin.team.get_me()["role"] == "viewer"
    admin.team.delete_key(key["id"])
    with pytest.raises(SlonbaseError):
        reader.admin.team.get_me()

    template = admin.templates.create({"name": "welcome", "subject": "Hi {{ name }}", "body": "<p>{{ name }}</p>"})
    assert admin.templates.update(template["id"], {"description": "x"})["description"] == "x"
    assert admin.templates.preview("Hi {{ name }}", "<p>x</p>", {"name": "Ann"})["subject"] == "Hi Ann"
    assert template["id"] in [t["id"] for t in admin.templates.get_full_list()]
    admin.templates.delete(template["id"])

    png = b"\x89PNG\r\n\x1a\n" + b"\0" * 20
    asset = admin.branding.upload(FileUpload("logo.png", png))
    assert admin.branding.rename(asset["id"], "Logo")["name"] == "Logo"
    assert httpx.get(admin.branding.get_url(asset["id"])).content == png
    admin.branding.delete(asset["id"])

    assert "items" in admin.jobs.get_runs(limit=5)
    assert isinstance(admin.automations.get_full_list(), list)
    assert isinstance(admin.extensions.get_all(), dict)
    assert isinstance(admin.extensions.get_settings(), list)
    assert re.match(r"\d+\.\d+", admin.system.get_status()["version"])
    assert isinstance(admin.system.get_warnings(), list)
    assert isinstance(admin.system.get_storage(), dict)
    assert isinstance(admin.system.clear_thumbs(), dict)


class Provider(WSGIRequestHandler):
    """An OpenID provider that says yes to everyone."""

    def log_message(self, *_):
        pass


def provide(environ, start):
    def answer(body):
        start("200 OK", [("Content-Type", "application/json")])
        return [json.dumps(body).encode()]

    if environ["PATH_INFO"] == "/token":
        return answer({"access_token": "t", "token_type": "Bearer"})
    if environ["PATH_INFO"] == "/user":
        return answer({"sub": "42", "email": "ann@example.com", "email_verified": True, "name": "Ann"})
    query = parse_qs(environ["QUERY_STRING"])
    back = {"code": "a-code", "state": query["state"][0]}
    if "no" in query.get("scope", []):
        back = {"error": "access_denied", "state": query["state"][0]}
    start("302 Found", [("Location", f"{query['redirect_uri'][0]}?{urlencode(back)}")])
    return []


def test_signing_in_with_oauth2(root, sb, make):
    with make_server("127.0.0.1", 0, provide, handler_class=Provider) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        at = f"http://127.0.0.1:{server.server_port}"
        urls = {"authURL": f"{at}/auth", "tokenURL": f"{at}/token", "userInfoURL": f"{at}/user"}
        provider = {"name": "oidc", "clientId": "id", "clientSecret": "secret", **urls}
        name = make("people", [TEXT], type="auth", oauth2={"enabled": True, "providers": [provider]})
        people = sb.collection(name)

        def browser(url):
            httpx.get(url, follow_redirects=True)

        result = people.auth_with_oauth2("oidc", browser, create_data={"title": "new"})
        assert (result.meta["email"], result.record.title) == ("ann@example.com", "new")
        assert sb.auth_store.record.id == result.record.id

        async def run():
            async def show(url):
                async with httpx.AsyncClient(follow_redirects=True) as http:
                    await http.get(url)

            async with AsyncSlonbase(root.base_url) as other:
                await other.collection(name).auth_with_oauth2("oidc", show)
                return other.auth_store.record.id

        assert asyncio.run(run()) == result.record.id
        with pytest.raises(SlonbaseError, match="access_denied"):
            people.auth_with_oauth2("oidc", browser, scopes=["no"])
        with pytest.raises(ValueError, match="nope"):
            people.auth_with_oauth2("nope", browser)
        server.shutdown()


def test_backups(root, sb, tmp_path):
    root.backups.create("test.zip")
    (backup,) = [b for b in root.backups.get_full_list() if b["key"] == "test.zip"]
    url = root.backups.get_download_url(root.files.get_token(), backup["key"])
    assert re.search(r"/api/backups/test\.zip\?token=.+", url)
    root.backups.save("test.zip", tmp_path / "test.zip")
    assert (tmp_path / "test.zip").read_bytes()[:2] == b"PK"
    root.backups.delete("test.zip")
    assert "test.zip" not in [b["key"] for b in root.backups.get_full_list()]


def test_the_async_client(root, make, tmp_path):
    fields = [TEXT, {"name": "file", "type": "file"}, {"name": "n", "type": "number"}]
    name = make("posts", fields)
    path = tmp_path / "a.txt"
    path.write_bytes(b"hello")

    async def run():
        async with AsyncSlonbase(root.base_url, token=root.auth_store.token) as sb:
            posts = sb.collection(name)
            await asyncio.gather(*(posts.create({"title": f"{n}", "n": n}) for n in range(10)))
            assert (await posts.get_list(1, 3, sort="n")).total_items == 10
            assert len(await posts.get_full_list(batch=4)) == 10
            record = await posts.create({"title": "file", "file": path})
            assert await sb.files.download(record, record.file) == b"hello"
            assert (await posts.import_records({"n": n} for n in range(5))).imported == 5
            assert (await posts.aggregate("max(n) as top")).items == [{"top": 9}]
            batch = sb.create_batch()
            batch.collection(name).create({"title": "b", "file": path})
            assert (await batch.send())[0]["status"] == 200
            with pytest.raises(SlonbaseError) as error:
                await posts.get_one("missing")
            assert error.value.status == 404

    asyncio.run(run())


def test_random_and_odd_input(root, sb, make):
    posts = sb.collection(make("posts", [TEXT, {"name": "role", "type": "text"}, {"name": "file", "type": "file"}]))
    root.collection(posts.id_or_name).import_records({"title": str(n)} for n in range(45))
    records = posts.get_full_list(sort="@random", batch=10)
    assert len({record.id for record in records}) == len(records) == 45
    with pytest.raises(ValueError):
        next(posts.iterate(sort="@random", batch=10))
    with pytest.raises(ValueError):
        posts.create({"file": FileUpload("a.txt", b"a", 'text/plain\r\nX: "\r\n\r\nadmin')})
    assert posts.get_list().total_items == 45


def test_what_a_sign_in_leaves(root, sb, make):
    name = make("users", [TEXT], type="auth")
    ann = root.collection(name).create({"email": "a@x.test", "password": PASSWORD, "passwordConfirm": PASSWORD})
    users = sb.collection(name.upper())
    result = users.auth_with_password("a@x.test", PASSWORD, fields="record.email")
    assert sb.auth_store.token == result.token != ""
    users.auth_refresh(fields="record.id,record.collectionId,record.collectionName")
    users.update(ann.id, {"title": "new"})
    assert sb.auth_store.record.title == "new"


def test_logs_by_cursor(root):
    first = root.logs.get_list(1, 2, cursor="", skip_total=True)
    second = root.logs.get_list(2, 2, cursor=first.cursor, skip_total=True)
    assert not {log["id"] for log in first.items} & {log["id"] for log in second.items}
