# Changelog

The versions follow [Semantic Versioning](https://semver.org). Before 1.0, a minor version can
change the API.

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
