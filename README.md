# slonbase Python SDK

The Python client for [slonbase](https://slonbase.com), the open-source backend platform on
PostgreSQL. It has type hints, a blocking client and one for asyncio, and needs Python 3.10 or
later.

```sh
pip install slonbase
```

```python
from slonbase import Slonbase

with Slonbase("https://app.example.com") as sb:
    sb.collection("users").auth_with_password("ann@example.com", "secret")

    posts = sb.collection("posts").get_list(
        1,
        20,
        filter=sb.filter("status = {:status}", status="live"),
        sort="-created",
        expand="author",
    )
    for post in posts.items:
        print(post.title, post.expand.author.name)
```

With asyncio, the methods are the same:

```python
from slonbase import AsyncSlonbase

async with AsyncSlonbase("https://app.example.com") as sb:
    posts = await sb.collection("posts").get_list()
```

> Before 1.0, a minor version can change the API: see the [changelog](https://github.com/slonbase/python-sdk/blob/main/CHANGELOG.md). It is tested
> with slonbase 2.8.

## Records

```python
posts = sb.collection("posts")

posts.get_list(1, 20, sort="-created")  # .items, .page, .per_page, .total_items, .total_pages
posts.get_full_list()  # a list of every record
for post in posts.iterate():  # or one after another, for very many (`async for` with asyncio)
    ...
posts.get_first_list_item('slug = "hello"')
posts.get_one("RECORD_ID", expand="author")

posts.create({"title": "Hello"})
posts.update("RECORD_ID", {"title": "Hello again"})
posts.upsert({"slug": "hello", "title": "Hello"}, on_conflict="slug")  # by a unique index
posts.delete("RECORD_ID")
```

A record is a `dict` whose fields can also be read as attributes: `post["title"]` or `post.title`.

Use `sb.filter()` for any value that isn't yours: it quotes texts, dates and numbers. It raises a
`ValueError` for a text that ends with a backslash, which slonbase up to 2.8.3 can't read safely. A
text with a backslash elsewhere needs a server after 2.8.3 to be found.

A `datetime` needs a time zone, and a `Decimal` keeps every digit in a field stored as `decimal`.

### Files

```python
from pathlib import Path
from slonbase import FileUpload

record = posts.create({"title": "Hello", "cover": Path("cover.png")})
posts.update(record.id, {"cover": FileUpload("made.txt", b"some bytes")})

content = sb.files.download(record, record.cover)
sb.files.save(record, record.cover, "copy.png")  # a part at a time, for large ones
address = sb.files.get_url(record, record.cover, thumb="100x100")
```

### Several writes that all apply, or none

```python
batch = sb.create_batch()  # batch requests must be on in the server's settings
batch.collection("orders").create({"total": 12})
batch.collection("stock").update("RECORD_ID", {"count-": 1})
batch.send()
```

### Search, nearest and totals

```python
# full-text search, the best match first; needs a full-text index of these fields
posts.search('quick -brown "fox jumps"', ["title", "body"])

# the closest first: a vector field and an embedding (a list or a NumPy array), or a place
sb.collection("docs").nearest("embedding", vector, per_page=10)
sb.collection("shops").nearest("location", {"lon": 23.32, "lat": 42.69})

# totals, calculated by PostgreSQL
sb.collection("orders").aggregate(
    ["count()", "sum(amount) as total"],
    group_by=["status", "date_trunc(month, created)"],
    sort="-total",
).items
```

A long vector makes a long address, which a proxy in front of the server may refuse until its
limit is raised.

### Many records at once

For superusers. It runs no hooks or API rules.

```python
result = posts.import_records({"title": line} for line in lines)  # sent as it is made
result = posts.import_records(Path("posts.csv"), format="csv", atomic=True)
print(result.imported, result.failed, result.errors)
```

### History

```python
for change in sb.collection("invoices").get_history("RECORD_ID").items:
    print(change.action, change.created, change.actor, change.before, change.after)
```

## Realtime

A subscription is a loop over the changes, as they happen:

```python
with sb.collection("posts").subscribe(filter='status = "live"') as events:
    for event in events:
        print(event.action, event.record.id)  # create, update or delete
```

```python
async with sb.collection("posts").subscribe("RECORD_ID") as events:  # with AsyncSlonbase
    async for event in events:
        ...
```

`sb.topic("room-1").subscribe()` gives the messages of a topic of your own, which SQL or a hook
sends, and `sb.realtime.subscribe("posts/*", "custom/room-1")` several topics over one connection.

- A lost connection comes back by itself, but what happened in between isn't sent again. Give
  `subscribe()` an `on_reconnect` function that loads your data anew.
- Each subscription has a connection of its own, and sees what whoever was signed in when it
  connected may see.
- The loop of the blocking client holds its thread. To end it from another one, call
  `events.close()`.
- To wait for an event with a time limit, use `asyncio.wait_for(anext(events), 5)` with
  `AsyncSlonbase`. What comes when the time is up is there the next time.

## Signing in

A program of your own is best served by an API key (Settings → Team in the dashboard):

```python
sb = Slonbase("https://app.example.com", token=os.environ["SLONBASE_API_KEY"])
```

As a user:

```python
users = sb.collection("users")
users.auth_with_password("ann@example.com", "secret")

otp_id = users.request_otp("ann@example.com")
users.auth_with_otp(otp_id, "123456")

users.auth_with_oauth2("google")  # opens the browser, for desktop and command line apps

sb.auth_store.record  # who is signed in
sb.auth_store.clear()  # sign out
users.revoke_tokens(sb.auth_store.record.id)  # or on every device
```

A new password ends every token of a record. After you change the password of who is signed in, sign
in again.

In a web app, **make a client for each request or user**, so that one's sign-in is never another's.
Clients can share their connections:

```python
from slonbase import AuthStore

for_this_request = sb.with_options(auth_store=AuthStore(token))
```

## Errors

Every request that fails raises a `SlonbaseError`:

```python
from slonbase import SlonbaseError

try:
    posts.create({})
except SlonbaseError as error:
    error.status  # 400, or 0 when there was no answer
    error.message  # what the server said
    error.field_errors  # {"title": FieldError(code="validation_required", message="Cannot be blank.")}
```

## Managing a server

`sb.admin` has what superusers manage. The client must be signed in as one or use an API key, whose
role says what it may do.

```python
# an email template, sent in the background; a repeated key sends nothing the second time
sb.admin.templates.send("TEMPLATE_ID", "ann@example.com", {"name": "Ann"}, idempotency_key="welcome-ann")

sb.admin.team.add_member("ann@example.com", "a-password", "viewer")
key = sb.admin.team.create_key("CI", role="developer", expires_days=90)["key"]

sb.admin.projects.create("shop", "owner@example.com", "a-password")
sb.admin.automations.run("AUTOMATION_ID")
sb.admin.jobs.get_runs(job="AUTOMATION_ID", limit=10)["items"]
sb.admin.system.get_status()["version"]
```

There are also `sb.admin.branding` and `sb.admin.extensions`. `projects.delete(name)` deletes a
project **with its database**; the server makes a backup first unless you pass `backup=False`.
Collections, settings, logs, backups, scheduled jobs and the SQL console are on the client itself:
`sb.collections`, `sb.settings`, and so on. `slonbase.types` describes the answers for type checkers.

## Options, and any other endpoint

```python
sb = Slonbase(url, timeout=10, lang="fr", headers={"X-App": "importer"})
sb.with_options(timeout=300).collection("reports").create({"year": 2030})

sb.send("/my/route", method="POST", body={"year": 2030}, query={"draft": True})
sb.request("/my/report.csv").text  # for an answer that isn't JSON
```

A read is tried up to two times again when the network fails or the server is busy (status 429,
502, 503 or 504), after the time the server asks for or a short one. Writes are never sent twice.
`retries=0` turns it off.

Quote a value that you put in a path yourself, with `urllib.parse.quote(name, safe="")`. A path with
a `.` or `..` between its slashes is refused, since it would lead elsewhere.

A client may be used by several threads, and stays usable in a process that is forked from yours. An
`AsyncSlonbase` belongs to one event loop at a time.

For a proxy or your own certificates, give it an `http_client` of [httpx](https://www.python-httpx.org).
Such a client keeps its own limits (100 connections, unless you say otherwise, of which each
subscription takes one), and must be made after a fork, not before.

httpx logs the address of each request at the level `INFO`, and the address of a protected file has its
token in it, which is good for a few minutes. If you keep such logs, raise the level:
`logging.getLogger("httpx").setLevel("WARNING")`.

## Coming from PocketBase

The methods have the names of PocketBase's SDKs, written as Python does: `getFirstListItem` is
`get_first_list_item`. Options such as `expand` are keyword arguments. How to move a server is in
the [migration guide](https://slonbase.com/docs/migrating-from-pocketbase/).

## Development

```sh
uv sync
uv run pytest
uv run mypy
uv run ruff check . && uv run ruff format --check .
```

The blocking client in `src/slonbase/_sync` is generated: change `src/slonbase/_async`, and run
`python scripts/generate_sync.py`.

The other tests need a slonbase server and an empty PostgreSQL database:

```sh
export SLONBASE_BIN=/path/to/slonbase
export DATABASE_URL='postgres://postgres:postgres@127.0.0.1:5432/sdk?sslmode=disable'
uv run scripts/test_server.sh
```

## License

[Apache 2.0](https://github.com/slonbase/python-sdk/blob/main/LICENSE). slonbase isn't affiliated with PocketBase.
