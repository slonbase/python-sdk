# Changelog

The versions follow [Semantic Versioning](https://semver.org). Before 1.0, a minor version can
change the API.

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
