"""The shapes of what ``sb.admin`` gives and takes: plain dictionaries, described for editors and
type checkers. A newer server may add keys."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

Role = Literal["owner", "admin", "developer", "viewer"]


class Project(TypedDict):
    name: str
    database: str
    hosts: list[str]
    """Its own host names."""
    path: str
    """Where it answers on this server, such as ``/p/shop/``."""
    role: str | None
    """Its own PostgreSQL role, if it has one."""
    external: bool
    """Whether its database was there before, and was connected."""
    server: str | None
    status: str
    statusDetail: str
    created: str


class ProjectDeleted(TypedDict):
    backup: str | None
    """The backup that was made first, if one was."""
    files: str | None
    databaseKept: str | None
    """Why the database was kept, if it was."""


class TeamMember(TypedDict):
    id: str
    email: str
    verified: bool
    created: str
    role: Role


class APIKey(TypedDict):
    id: str
    name: str
    prefix: str
    """How the key starts, to tell it by."""
    role: Role
    superuser: str
    """The id of the superuser it acts for."""
    created: str
    expires: str
    """Empty when it doesn't expire."""
    allowedIPs: list[str]
    lastUsed: str | None


class NewAPIKey(APIKey):
    key: str
    """The key itself, which is in this answer only."""


class Capability(TypedDict):
    id: str
    roles: list[Role]


class Team(TypedDict):
    members: list[TeamMember]
    apiKeys: list[APIKey]
    capabilities: list[Capability]
    """Which roles may do what."""


class Me(TypedDict):
    id: str
    email: str
    role: Role


class JobRun(TypedDict):
    id: str
    kind: str
    """``backup``, or ``cron`` for scheduled jobs and automations."""
    job: str
    """The id of the job."""
    trigger: str
    """What started it, such as ``manual``."""
    started: str
    finished: str | None
    durationMs: int | None
    status: Literal["running", "ok", "error", "skipped"]
    detail: str
    meta: dict[str, Any] | None
    """For an automation, its steps."""


class JobRuns(TypedDict):
    items: list[JobRun]
    total: int
    """The totals leave the ``status`` that was asked for aside."""
    ok: int
    errors: int


class EmailTemplate(TypedDict):
    id: str
    name: str
    description: str
    subject: str
    body: str
    sample: dict[str, Any]
    created: str
    updated: str


class TemplateSent(TypedDict):
    id: str
    queued: int
    """How many emails were queued."""
    duplicate: bool
    """Whether nothing was sent, since the ``idempotency_key`` was used before."""


class Mail(TypedDict):
    subject: str
    html: str


class BrandingAsset(TypedDict):
    id: str
    name: str
    mime: str
    size: int
    created: str
    usedBy: list[Any]


class ExtensionSettings(TypedDict):
    name: str
    title: str
    fields: list[dict[str, Any]]
    values: dict[str, Any]


class SystemWarning(TypedDict):
    code: str
    title: str
    message: str
    subject: str
    link: str
