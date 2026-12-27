"""What superusers and servers manage, apart from the collections and records."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, cast

from .._encode import segment
from .._models import FileUpload
from ..types import (
    BrandingAsset,
    EmailTemplate,
    ExtensionSettings,
    JobRuns,
    Mail,
    Me,
    NewAPIKey,
    Project,
    ProjectDeleted,
    Role,
    SystemWarning,
    Team,
    TemplateSent,
)

if TYPE_CHECKING:
    from .client import AsyncSlonbase


class AsyncAdmin:
    """The admin services over a client, which must be signed in as a superuser or with an API key.
    What each may do follows the role. They need slonbase 2.8."""

    def __init__(self, client: AsyncSlonbase) -> None:
        self.projects = AsyncProjectService(client)
        self.team = AsyncTeamService(client)
        self.automations = AsyncAutomationService(client)
        self.jobs = AsyncJobService(client)
        self.templates = AsyncTemplateService(client)
        self.branding = AsyncBrandingService(client)
        self.extensions = AsyncExtensionService(client)
        self.system = AsyncSystemService(client)


class AsyncAdminService:
    def __init__(self, client: AsyncSlonbase) -> None:
        self._client = client

    async def _call(
        self, method: str, path: str, body: Mapping[str, Any] | None = None, *, slow: bool = False, **query: Any
    ) -> Any:
        return await self._client._data(path, method=method, body=body, query=query, slow=slow, kind=object)


class AsyncProjectService(AsyncAdminService):
    """The projects of an installation."""

    async def get_full_list(self) -> list[Project]:
        return cast("list[Project]", (await self._call("GET", "/api/projects"))["items"])

    async def get_one(self, name: str) -> Project:
        return cast(Project, await self._call("GET", f"/api/projects/{segment(name)}"))

    async def create(
        self,
        name: str,
        superuser_email: str | None = None,
        superuser_password: str | None = None,
        *,
        own_role: bool = False,
        database_url: str | None = None,
    ) -> Project:
        """Makes a project.

        :param own_role: Gives it a PostgreSQL role of its own.
        :param database_url: Connects a database that exists, in place of making one.
        """
        given = {
            "superuserEmail": superuser_email,
            "superuserPassword": superuser_password,
            "ownRole": own_role or None,
            "databaseUrl": database_url,
        }
        body = {"name": name, **_given(given)}
        return cast(Project, await self._call("POST", "/api/projects", body, slow=True))

    async def update(self, name: str, *, hosts: Sequence[str]) -> Project:
        """Sets its own host names."""
        return cast(Project, await self._call("PATCH", f"/api/projects/{segment(name)}", {"hosts": _listed(hosts)}))

    async def delete(self, name: str, *, backup: bool = True) -> ProjectDeleted:
        """DELETES a project with its database. A backup is made first, unless ``backup`` is false."""
        path = f"/api/projects/{segment(name)}"
        return cast(ProjectDeleted, await self._call("DELETE", path, slow=True, confirm=name, backup=backup))

    async def restart(self, name: str) -> None:
        """Opens its connections and loads its hooks anew, on the instance that answers."""
        await self._call("POST", f"/api/projects/{segment(name)}/restart", slow=True)

    async def get_settings(self, name: str) -> dict[str, Any]:
        """Its settings, without passwords and secrets."""
        return cast("dict[str, Any]", await self._call("GET", f"/api/projects/{segment(name)}/settings"))

    async def update_settings(self, name: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return cast("dict[str, Any]", await self._call("PATCH", f"/api/projects/{segment(name)}/settings", body))

    async def get_overview(self) -> list[dict[str, Any]]:
        """Every installation with its status, size and traffic. The first is the main one."""
        return cast("list[dict[str, Any]]", (await self._call("GET", "/api/projects/overview"))["items"])


class AsyncTeamService(AsyncAdminService):
    """The superusers, their roles and their API keys."""

    async def get_all(self) -> Team:
        return cast(Team, await self._call("GET", "/api/team"))

    async def get_me(self) -> Me:
        """Whom this client acts for, and with which role."""
        return cast(Me, await self._call("GET", "/api/team/me"))

    async def add_member(self, email: str, password: str, role: Role) -> dict[str, Any]:
        """Adds a superuser with a role. For owners who are signed in, not for API keys. Needs
        slonbase 2.8.3."""
        # (without a role the server makes an owner)
        if not role:
            raise ValueError("A role is needed.")
        body = {"email": email, "password": password, "passwordConfirm": password}
        path = "/api/collections/_superusers/records"
        # (an older server doesn't read the role, and makes an owner)
        version = str((await self._call("GET", "/api/system/status"))["version"])
        if [int(n) for n in re.findall(r"\d+", version)[:3]] < [2, 8, 3]:
            raise RuntimeError(f"Adding a member with a role needs slonbase 2.8.3 or later: the server has {version}.")
        return cast("dict[str, Any]", await self._call("POST", path, body, role=role))

    async def remove_member(self, superuser_id: str) -> None:
        """Removes a superuser, with their API keys. For owners who are signed in."""
        await self._call("DELETE", f"/api/collections/_superusers/records/{segment(superuser_id)}")

    async def set_role(self, superuser_id: str, role: Role) -> None:
        await self._call("PATCH", f"/api/team/members/{segment(superuser_id)}", {"role": role})

    async def create_key(
        self, name: str, *, role: Role = "viewer", expires_days: int = 0, allowed_ips: Sequence[str] = ()
    ) -> NewAPIKey:
        """Makes an API key. The key itself is in this answer only. For those who are signed in.

        :param role: ``viewer``, the default, can only read.
        :param expires_days: 0, the default, is never.
        :param allowed_ips: Addresses or ranges it works from, such as ``10.0.0.0/8``; without any, all.
        """
        body = {"name": name, "role": role, "expiresDays": expires_days, "allowedIPs": _listed(allowed_ips)}
        return cast(NewAPIKey, await self._call("POST", "/api/team/keys", body))

    async def delete_key(self, id: str) -> None:
        await self._call("DELETE", f"/api/team/keys/{segment(id)}")


class AsyncAutomationService(AsyncAdminService):
    """Automations and scheduled jobs. How one is described is in slonbase's automations guide."""

    async def get_full_list(self) -> list[dict[str, Any]]:
        return cast("list[dict[str, Any]]", await self._call("GET", "/api/automations"))

    async def create(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Makes one. ``secrets``, for webhooks, is in this answer only."""
        return cast("dict[str, Any]", await self._call("POST", "/api/automations", body))

    async def update(self, id: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return cast("dict[str, Any]", await self._call("PATCH", f"/api/automations/{segment(id)}", body))

    async def delete(self, id: str) -> None:
        await self._call("DELETE", f"/api/automations/{segment(id)}")

    async def run(self, id: str) -> None:
        """Starts one now. It runs in the background: see ``jobs.get_runs(job=id)``."""
        await self._call("POST", f"/api/automations/{segment(id)}")

    async def preview(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Checks one without saving it: when it would run and, for a cleanup, what it would delete."""
        return cast("dict[str, Any]", await self._call("POST", "/api/cron-preview", body))


class AsyncJobService(AsyncAdminService):
    """What backups, scheduled jobs and automations did."""

    async def get_runs(
        self, *, kind: str | None = None, job: str | None = None, status: str | None = None, limit: int | None = None
    ) -> JobRuns:
        """The runs, the newest first.

        :param kind: ``backup`` or ``cron``.
        :param job: The id of an automation or a scheduled job.
        :param status: ``running``, ``ok``, ``error`` or ``skipped``.
        :param limit: 50 by default, 200 at most.
        """
        return cast(JobRuns, await self._call("GET", "/api/jobs/runs", kind=kind, job=job, status=status, limit=limit))


class AsyncTemplateService(AsyncAdminService):
    """Email templates: ``name``, ``description``, ``subject``, ``body`` (HTML) and ``sample``. The
    subject and body use Jinja's syntax: ``Hello {{ name }}``."""

    async def get_full_list(self) -> list[EmailTemplate]:
        return cast("list[EmailTemplate]", (await self._call("GET", "/api/templates"))["items"])

    async def create(self, body: Mapping[str, Any]) -> EmailTemplate:
        return cast(EmailTemplate, await self._call("POST", "/api/templates", body))

    async def update(self, id: str, body: Mapping[str, Any]) -> EmailTemplate:
        return cast(EmailTemplate, await self._call("PATCH", f"/api/templates/{segment(id)}", body))

    async def delete(self, id: str) -> None:
        await self._call("DELETE", f"/api/templates/{segment(id)}")

    async def preview(self, subject: str, body: str, data: Mapping[str, Any] | None = None) -> Mail:
        """What a template comes to, without saving or sending it."""
        given = {"subject": subject, "body": body, "data": data}
        return cast(Mail, await self._call("POST", "/api/templates/preview", _given(given)))

    async def test(self, id: str, email: str, data: Mapping[str, Any] | None = None) -> None:
        """Sends it to one address, with ``data`` or its sample, and waits until it is sent."""
        await self._call("POST", f"/api/templates/{segment(id)}/test", _given({"email": email, "data": data}))

    async def send(
        self,
        id: str,
        to: str | Iterable[str],
        data: Mapping[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> TemplateSent:
        """Sends it to up to 10 addresses, in the background.

        :param idempotency_key: Sends nothing the second time it is given, for 7 days: for a request
            you may repeat.
        """
        body = _given({"to": to if isinstance(to, str) else list(to), "data": data})
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        path = f"/api/templates/{segment(id)}/send"
        return cast(TemplateSent, await self._client._data(path, method="POST", body=body, headers=headers))


class AsyncBrandingService(AsyncAdminService):
    """Images for sign-in pages and emails."""

    async def get_full_list(self) -> list[BrandingAsset]:
        return cast("list[BrandingAsset]", await self._call("GET", "/api/branding/assets"))

    async def upload(self, file: FileUpload | Path | IO[bytes]) -> BrandingAsset:
        return cast(BrandingAsset, await self._call("POST", "/api/branding/assets", {"file": file}))

    async def rename(self, id: str, name: str) -> BrandingAsset:
        return cast(BrandingAsset, await self._call("PATCH", f"/api/branding/assets/{segment(id)}", {"name": name}))

    async def delete(self, id: str) -> None:
        await self._call("DELETE", f"/api/branding/assets/{segment(id)}")

    def get_url(self, id: str) -> str:
        """The address of an image, which anyone can open."""
        return self._client.build_url(f"/api/branding/assets/{segment(id)}")


class AsyncExtensionService(AsyncAdminService):
    """What hooks add to an installation."""

    async def get_all(self) -> dict[str, Any]:
        """The hooks, routes, jobs and settings pages that are loaded."""
        return cast("dict[str, Any]", await self._call("GET", "/api/extensions"))

    async def get_settings(self) -> list[ExtensionSettings]:
        """The settings pages that hooks declare, with their values."""
        return cast("list[ExtensionSettings]", await self._call("GET", "/api/extensions/settings"))

    async def update_settings(self, name: str, values: Mapping[str, Any]) -> Any:
        return await self._call("PATCH", f"/api/extensions/settings/{segment(name)}", {"values": dict(values)})


class AsyncSystemService(AsyncAdminService):
    async def get_status(self) -> dict[str, Any]:
        """The version, instances, database, storage and checks of the installation."""
        return cast("dict[str, Any]", await self._call("GET", "/api/system/status"))

    async def get_warnings(self) -> list[SystemWarning]:
        """What in the settings and collections deserves a look."""
        return cast("list[SystemWarning]", (await self._call("GET", "/api/settings/warnings"))["items"])

    async def get_storage(self) -> dict[str, Any]:
        """Where files are, and the space they take."""
        return cast("dict[str, Any]", await self._call("GET", "/api/settings/storage"))

    async def clear_thumbs(self) -> dict[str, Any]:
        """Deletes the thumbnails, which are made again when asked for."""
        return cast("dict[str, Any]", await self._call("POST", "/api/settings/storage/clear-thumbs", slow=True))


def _given(body: Mapping[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in body.items() if value is not None}


def _listed(value: Sequence[str]) -> list[str]:
    # (a text is a sequence too, of its letters)
    return [value] if isinstance(value, str) else list(value)
