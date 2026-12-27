# Generated from ../_async by scripts/generate_sync.py: change that file, not this one.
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
    from .client import Slonbase


class Admin:
    """The admin services over a client, which must be signed in as a superuser or with an API key.
    What each may do follows the role. They need slonbase 2.8."""

    def __init__(self, client: Slonbase) -> None:
        self.projects = ProjectService(client)
        self.team = TeamService(client)
        self.automations = AutomationService(client)
        self.jobs = JobService(client)
        self.templates = TemplateService(client)
        self.branding = BrandingService(client)
        self.extensions = ExtensionService(client)
        self.system = SystemService(client)


class AdminService:
    def __init__(self, client: Slonbase) -> None:
        self._client = client

    def _call(
        self, method: str, path: str, body: Mapping[str, Any] | None = None, *, slow: bool = False, **query: Any
    ) -> Any:
        return self._client._data(path, method=method, body=body, query=query, slow=slow, kind=object)


class ProjectService(AdminService):
    """The projects of an installation."""

    def get_full_list(self) -> list[Project]:
        return cast("list[Project]", (self._call("GET", "/api/projects"))["items"])

    def get_one(self, name: str) -> Project:
        return cast(Project, self._call("GET", f"/api/projects/{segment(name)}"))

    def create(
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
        return cast(Project, self._call("POST", "/api/projects", body, slow=True))

    def update(self, name: str, *, hosts: Sequence[str]) -> Project:
        """Sets its own host names."""
        return cast(Project, self._call("PATCH", f"/api/projects/{segment(name)}", {"hosts": _listed(hosts)}))

    def delete(self, name: str, *, backup: bool = True) -> ProjectDeleted:
        """DELETES a project with its database. A backup is made first, unless ``backup`` is false."""
        path = f"/api/projects/{segment(name)}"
        return cast(ProjectDeleted, self._call("DELETE", path, slow=True, confirm=name, backup=backup))

    def restart(self, name: str) -> None:
        """Opens its connections and loads its hooks anew, on the instance that answers."""
        self._call("POST", f"/api/projects/{segment(name)}/restart", slow=True)

    def get_settings(self, name: str) -> dict[str, Any]:
        """Its settings, without passwords and secrets."""
        return cast("dict[str, Any]", self._call("GET", f"/api/projects/{segment(name)}/settings"))

    def update_settings(self, name: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return cast("dict[str, Any]", self._call("PATCH", f"/api/projects/{segment(name)}/settings", body))

    def get_overview(self) -> list[dict[str, Any]]:
        """Every installation with its status, size and traffic. The first is the main one."""
        return cast("list[dict[str, Any]]", (self._call("GET", "/api/projects/overview"))["items"])


class TeamService(AdminService):
    """The superusers, their roles and their API keys."""

    def get_all(self) -> Team:
        return cast(Team, self._call("GET", "/api/team"))

    def get_me(self) -> Me:
        """Whom this client acts for, and with which role."""
        return cast(Me, self._call("GET", "/api/team/me"))

    def add_member(self, email: str, password: str, role: Role) -> dict[str, Any]:
        """Adds a superuser with a role. For owners who are signed in, not for API keys. Needs
        slonbase 2.8.3."""
        # (without a role the server makes an owner)
        if not role:
            raise ValueError("A role is needed.")
        body = {"email": email, "password": password, "passwordConfirm": password}
        path = "/api/collections/_superusers/records"
        # (an older server doesn't read the role, and makes an owner)
        version = str((self._call("GET", "/api/system/status"))["version"])
        if [int(n) for n in re.findall(r"\d+", version)[:3]] < [2, 8, 3]:
            raise RuntimeError(f"Adding a member with a role needs slonbase 2.8.3 or later: the server has {version}.")
        return cast("dict[str, Any]", self._call("POST", path, body, role=role))

    def remove_member(self, superuser_id: str) -> None:
        """Removes a superuser, with their API keys. For owners who are signed in."""
        self._call("DELETE", f"/api/collections/_superusers/records/{segment(superuser_id)}")

    def set_role(self, superuser_id: str, role: Role) -> None:
        self._call("PATCH", f"/api/team/members/{segment(superuser_id)}", {"role": role})

    def create_key(
        self, name: str, *, role: Role = "viewer", expires_days: int = 0, allowed_ips: Sequence[str] = ()
    ) -> NewAPIKey:
        """Makes an API key. The key itself is in this answer only. For those who are signed in.

        :param role: ``viewer``, the default, can only read.
        :param expires_days: 0, the default, is never.
        :param allowed_ips: Addresses or ranges it works from, such as ``10.0.0.0/8``; without any, all.
        """
        body = {"name": name, "role": role, "expiresDays": expires_days, "allowedIPs": _listed(allowed_ips)}
        return cast(NewAPIKey, self._call("POST", "/api/team/keys", body))

    def delete_key(self, id: str) -> None:
        self._call("DELETE", f"/api/team/keys/{segment(id)}")


class AutomationService(AdminService):
    """Automations and scheduled jobs. How one is described is in slonbase's automations guide."""

    def get_full_list(self) -> list[dict[str, Any]]:
        return cast("list[dict[str, Any]]", self._call("GET", "/api/automations"))

    def create(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Makes one. ``secrets``, for webhooks, is in this answer only."""
        return cast("dict[str, Any]", self._call("POST", "/api/automations", body))

    def update(self, id: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return cast("dict[str, Any]", self._call("PATCH", f"/api/automations/{segment(id)}", body))

    def delete(self, id: str) -> None:
        self._call("DELETE", f"/api/automations/{segment(id)}")

    def run(self, id: str) -> None:
        """Starts one now. It runs in the background: see ``jobs.get_runs(job=id)``."""
        self._call("POST", f"/api/automations/{segment(id)}")

    def preview(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Checks one without saving it: when it would run and, for a cleanup, what it would delete."""
        return cast("dict[str, Any]", self._call("POST", "/api/cron-preview", body))


class JobService(AdminService):
    """What backups, scheduled jobs and automations did."""

    def get_runs(
        self, *, kind: str | None = None, job: str | None = None, status: str | None = None, limit: int | None = None
    ) -> JobRuns:
        """The runs, the newest first.

        :param kind: ``backup`` or ``cron``.
        :param job: The id of an automation or a scheduled job.
        :param status: ``running``, ``ok``, ``error`` or ``skipped``.
        :param limit: 50 by default, 200 at most.
        """
        return cast(JobRuns, self._call("GET", "/api/jobs/runs", kind=kind, job=job, status=status, limit=limit))


class TemplateService(AdminService):
    """Email templates: ``name``, ``description``, ``subject``, ``body`` (HTML) and ``sample``. The
    subject and body use Jinja's syntax: ``Hello {{ name }}``."""

    def get_full_list(self) -> list[EmailTemplate]:
        return cast("list[EmailTemplate]", (self._call("GET", "/api/templates"))["items"])

    def create(self, body: Mapping[str, Any]) -> EmailTemplate:
        return cast(EmailTemplate, self._call("POST", "/api/templates", body))

    def update(self, id: str, body: Mapping[str, Any]) -> EmailTemplate:
        return cast(EmailTemplate, self._call("PATCH", f"/api/templates/{segment(id)}", body))

    def delete(self, id: str) -> None:
        self._call("DELETE", f"/api/templates/{segment(id)}")

    def preview(self, subject: str, body: str, data: Mapping[str, Any] | None = None) -> Mail:
        """What a template comes to, without saving or sending it."""
        given = {"subject": subject, "body": body, "data": data}
        return cast(Mail, self._call("POST", "/api/templates/preview", _given(given)))

    def test(self, id: str, email: str, data: Mapping[str, Any] | None = None) -> None:
        """Sends it to one address, with ``data`` or its sample, and waits until it is sent."""
        self._call("POST", f"/api/templates/{segment(id)}/test", _given({"email": email, "data": data}))

    def send(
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
        return cast(TemplateSent, self._client._data(path, method="POST", body=body, headers=headers))


class BrandingService(AdminService):
    """Images for sign-in pages and emails."""

    def get_full_list(self) -> list[BrandingAsset]:
        return cast("list[BrandingAsset]", self._call("GET", "/api/branding/assets"))

    def upload(self, file: FileUpload | Path | IO[bytes]) -> BrandingAsset:
        return cast(BrandingAsset, self._call("POST", "/api/branding/assets", {"file": file}))

    def rename(self, id: str, name: str) -> BrandingAsset:
        return cast(BrandingAsset, self._call("PATCH", f"/api/branding/assets/{segment(id)}", {"name": name}))

    def delete(self, id: str) -> None:
        self._call("DELETE", f"/api/branding/assets/{segment(id)}")

    def get_url(self, id: str) -> str:
        """The address of an image, which anyone can open."""
        return self._client.build_url(f"/api/branding/assets/{segment(id)}")


class ExtensionService(AdminService):
    """What hooks add to an installation."""

    def get_all(self) -> dict[str, Any]:
        """The hooks, routes, jobs and settings pages that are loaded."""
        return cast("dict[str, Any]", self._call("GET", "/api/extensions"))

    def get_settings(self) -> list[ExtensionSettings]:
        """The settings pages that hooks declare, with their values."""
        return cast("list[ExtensionSettings]", self._call("GET", "/api/extensions/settings"))

    def update_settings(self, name: str, values: Mapping[str, Any]) -> Any:
        return self._call("PATCH", f"/api/extensions/settings/{segment(name)}", {"values": dict(values)})


class SystemService(AdminService):
    def get_status(self) -> dict[str, Any]:
        """The version, instances, database, storage and checks of the installation."""
        return cast("dict[str, Any]", self._call("GET", "/api/system/status"))

    def get_warnings(self) -> list[SystemWarning]:
        """What in the settings and collections deserves a look."""
        return cast("list[SystemWarning]", (self._call("GET", "/api/settings/warnings"))["items"])

    def get_storage(self) -> dict[str, Any]:
        """Where files are, and the space they take."""
        return cast("dict[str, Any]", self._call("GET", "/api/settings/storage"))

    def clear_thumbs(self) -> dict[str, Any]:
        """Deletes the thumbnails, which are made again when asked for."""
        return cast("dict[str, Any]", self._call("POST", "/api/settings/storage/clear-thumbs", slow=True))


def _given(body: Mapping[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in body.items() if value is not None}


def _listed(value: Sequence[str]) -> list[str]:
    # (a text is a sequence too, of its letters)
    return [value] if isinstance(value, str) else list(value)
