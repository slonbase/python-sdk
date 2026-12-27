# Changelog

The versions follow [Semantic Versioning](https://semver.org). Before 1.0, a minor version can
change the API.

## 0.3.2

Security, **upgrade now**:

- A `content_type` with a line break in it is refused. `FileUpload(name, content, content_type)` with a
  type that someone else chose let them set any other field of the record, or replace the writes of a
  whole batch.
- Processes that were forked from one client, as by `multiprocessing` or a web server that loads the app
  first, could read each other's answers. Each now has connections of its own.
- Errors no longer show a token that has a line break or a space at its end, nor a file token, not even
  that of an address that the server redirects to. The `repr()` of a sign-in no longer shows its token,
  nor those of an OAuth2 provider.
- An `on_change` listener that raises keeps no other listener from saving a sign-out.
- `with_options(headers=...)` replaces a header whatever its case. `authorization` over
  `Authorization` sent both.

Fixed, in realtime:

- `asyncio.wait_for(anext(events), ...)` no longer ends the connection and loses events.
- `events.close()` and `sb.close()` end a loop at once while it waits to reconnect. While it waits for
  the server's answer, asyncio does too, and the blocking client after its `timeout` at most.
- Subscriptions no longer take the connections that requests need: past 100 of them, both failed.
- A subscription that was cancelled while it reconnected still comes back, and calls `on_reconnect`.
- Connections that are cut again and again are reopened more and more slowly, and not before the time
  the server asks for, up to 90 seconds.

Fixed:

- An answer that isn't the API's, such as the page of a proxy or of a wrong address, raises a
  `SlonbaseError`. It looked like an empty record, or raised something else.
- `auth_refresh()` no longer undoes a sign-out, or another sign-in, that happened while it ran.
- `get_full_list(sort="@random")` gives every record once: over several pages it repeated some and
  missed others. `iterate(sort="@random")` raises a `ValueError` when there is more than one page.
- An `Enum` that is a `str` or an `int` counts as its value in a filter or a query.
- `fields` works with every way to sign in.
- One text for `hosts`, `allowed_ips` or `scopes` is a list of one, and not of its letters.
- `auth_store.record` follows changes also when the collection's name was given in another case.
- `auth_with_oauth2()` says so when there is no web browser, and doesn't wait in vain.
- An `AuthStore` of your own that is empty, by its `len()`, is used and not replaced.
- `sb.files` takes a record that has a `collectionName` only.
- One `AsyncSlonbase` works in one `asyncio.run()` after another.

New: `sb.logs.get_list()` takes `cursor` and `skip_total`, as records do. It needs slonbase 2.8.4.

What to look out for:

- `confirm_password_reset()` signs out when the new password is the signed-in record's, as
  `confirm_email_change()` does: its tokens have ended.
- An address with a user, a `?` or a `#` in it is refused with a `ValueError`: it never worked.
- A write that the server redirects raises an error, also when your `http_client` follows redirects: it
  would have become a read.

## 0.3.1

- The files on PyPI are signed: each has an attestation that it was built from this repository, by
  its release workflow.
- The links to the changelog and the license work on the project's page on PyPI.

Nothing changes in the client itself.

## 0.3.0

Security, **upgrade now**:

- An id of `.` or `..` is refused with a `404` error, and so is a path that has one. They were taken
  for steps up the path: `delete("..")` on a collection's records, by a superuser or an API key,
  deleted the collection.
- A client that acts as someone else, from `impersonate()` or `with_options(auth_store=...)`, no
  longer sends an `Authorization` header that was given in `headers`.
- Clients that share connections share no cookies.

New:

- `sb.admin`: projects, the team and its API keys, automations, job runs, email templates, branding,
  extensions and the system's status. It needs slonbase 2.8.
- `iterate()` goes through every record one after another. It and `get_full_list()` page by cursor
  where the server can, so records that are added or removed meanwhile make them neither skip nor
  repeat any. `get_list()` takes and returns a `cursor`.
- Reads are tried again when the network fails or the server is busy (`retries`, 2 by default).
- `auth_with_oauth2()`: the whole sign-in in a browser, for desktop and command line apps.
- `sb.request()` gives the answer itself; `files.save()` and `backups.save()` write one to a file.
- `collections`: `get_scaffolds()`, `get_oauth2_providers()`, `dry_run_view()`, `get_counts()` and
  `get_time_series()`. `settings`: `generate_apple_client_secret()`, `preview_mail()` and
  `explain_rate_limits()`. `sql.get_status()`, `max_rows` for `sql.run()`, and `identity` for
  `backups.restore()`.

Fixed:

- `sb.filter()` writes backslashes as servers after 2.8.3 read them, so a value such as `C:\new`
  finds itself there. **Upgrade the server first:** on 2.8.3 and earlier, a value with a backslash
  now finds nothing. It still can't change the rest of a filter on either.
- `topic()` refuses a name that the server would refuse.

## 0.2.0

- Realtime: `collection(...).subscribe()` for changes of records, `topic(...).subscribe()` for
  messages of your own, and `realtime.subscribe()` for several topics over one connection. A lost
  connection comes back by itself.

## 0.1.0

The first version, with a blocking client (`Slonbase`) and one for asyncio (`AsyncSlonbase`).

- Records: reading, writing, files, batches, bulk imports.
- Signing in with a password, a one-time password, an OAuth2 code or an API key; second factors,
  verification, password reset, email change, impersonation and ending every session.
- What slonbase adds: upserts by a unique index, aggregates, full-text search, the nearest vectors
  and places, record history and materialized views.
- The services of an installation: collections, settings, logs, backups, scheduled jobs and the SQL
  console.

Not in it yet: realtime.
