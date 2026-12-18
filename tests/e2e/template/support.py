"""
Helpers for the template e2e suite.
"""

import re
import secrets
import time
import warnings
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from ucloud_sandbox import (
    BuildException,
    Template,
    TemplateBuildStatus,
    TemplateBuildStatusResponse,
)
from ucloud_sandbox.api import encode_path_param
from ucloud_sandbox.api.client.api.templates import (
    delete_templates_template_id,
    get_templates,
)
from ucloud_sandbox.api.client.models.error import Error
from ucloud_sandbox.api.client_sync import get_api_client
from ucloud_sandbox.connection_config import ConnectionConfig
from ucloud_sandbox.template.logger import LogEntry
from ucloud_sandbox.template.types import BuildInfo

from ..support import E2ESettings

TEMPLATE_TEST_TIMEOUT = 240
"""Per-test timeout for template builds.

A build runs on the server and its final readiness step loops until the ready
command exits 0, so a wrong ready condition would otherwise sit until the
global `timeout = 300` in pytest.ini and be reported as a whole-test timeout.
A tighter bound makes that failure point at the build itself; tests that build
more than one template set their own larger `pytest.mark.timeout`.
"""


@dataclass
class BuiltTemplate:
    """A template build started by the suite."""

    name: str
    build_info: BuildInfo

    @property
    def template_id(self) -> str:
        return self.build_info.template_id


class TemplateTracker:
    """Builds templates with unique names and deletes them when the session ends.

    Templates are deleted at the very end of the session, after all per-test
    sandbox trackers have killed the sandboxes created from them. Cleanup also
    lists the project's templates, so a template whose build failed before its
    `BuildInfo` reached the test (or one left behind by a crashed run) is still
    removed when it carries this run's name prefix.
    """

    def __init__(self, settings: E2ESettings):
        self.settings = settings
        self.run_id = time.strftime("%m%d%H%M%S") + secrets.token_hex(2)
        self._counter = 0
        self._built: List[BuiltTemplate] = []
        self._pending: List[str] = []

    @property
    def prefix(self) -> str:
        return (
            re.sub(r"[^a-z0-9-]+", "-", self.settings.name_prefix.lower()).strip("-")
            or "e2e"
        )

    @property
    def run_prefix(self) -> str:
        return f"{self.prefix}-{self.run_id}-"

    def name(self, label: str) -> str:
        self._counter += 1
        label = re.sub(r"[^a-z0-9-]+", "-", label.lower()).strip("-") or "template"
        return f"{self.run_prefix}t{self._counter}-{label}"

    def _params(self, kwargs: Dict[str, Any]) -> Dict[str, Any]:
        return {**self.settings.api_params(), **kwargs}

    def reserve(self, name: str) -> None:
        """Record a template name before building so a failed build is still cleaned up."""
        alias = name.split(":", 1)[0]
        if alias not in self._pending:
            self._pending.append(alias)

    def register(self, name: str, build_info: BuildInfo) -> BuiltTemplate:
        alias = name.split(":", 1)[0]
        if alias in self._pending:
            self._pending.remove(alias)
        built = BuiltTemplate(name=name, build_info=build_info)
        self._built.append(built)
        return built

    def build(
        self,
        template: Any,
        name: Optional[str] = None,
        label: str = "template",
        **kwargs: Any,
    ) -> BuiltTemplate:
        name = name or self.name(label)
        self.reserve(name)
        build_info = Template.build(template, name, **self._params(kwargs))
        return self.register(name, build_info)

    def build_in_background(
        self,
        template: Any,
        name: Optional[str] = None,
        label: str = "template",
        **kwargs: Any,
    ) -> BuiltTemplate:
        name = name or self.name(label)
        self.reserve(name)
        build_info = Template.build_in_background(template, name, **self._params(kwargs))
        return self.register(name, build_info)

    def cleanup_stale(self) -> List[str]:
        """Delete leftover templates from earlier runs (same name prefix)."""
        listed, error = self._list_templates()
        if error:
            warnings.warn(f"could not list templates for cleanup: {error}")
            return []
        stale_prefix = f"{self.prefix}-"
        removed: List[str] = []
        for template_id, names in listed:
            alias = self._prefixed_name(names, stale_prefix)
            if alias is None or alias.startswith(self.run_prefix):
                continue  # not ours, or this run's own templates (removed at the end)
            if self._delete_template(template_id) is None:
                removed.append(alias)
        return removed

    def cleanup(self) -> None:
        if self.settings.keep:
            if self._built or self._pending:
                print(
                    "\n--e2e-keep: left templates "
                    f"{[b.name for b in self._built] + self._pending}"
                )
            return

        # Tracked builds are deleted by template ID; then every template the
        # project lists under this run's name prefix is deleted too, catching
        # builds that failed before their `BuildInfo` reached the test.
        targets: Dict[str, str] = {
            built.template_id: built.name for built in self._built
        }
        listed, list_error = self._list_templates()
        for template_id, names in listed:
            alias = self._prefixed_name(names, self.run_prefix)
            if alias is not None:
                targets.setdefault(template_id, alias)
        for alias in self._pending:
            targets.setdefault(alias, alias)

        errors: List[str] = []
        if list_error:
            errors.append(f"list templates: {list_error}")
        for target, label in targets.items():
            error = self._delete_template(target)
            if error:
                errors.append(f"{label} ({target}): {error}")
        if errors:
            warnings.warn(
                "template e2e cleanup failed:\n" + "\n".join(errors),
                stacklevel=2,
            )

    @staticmethod
    def _prefixed_name(names: List[str], prefix: str) -> Optional[str]:
        """The first template name (last path segment, without tag) with `prefix`."""
        for name in names:
            alias = name.rsplit("/", 1)[-1].split(":", 1)[0]
            if alias.startswith(prefix):
                return alias
        return None

    def _list_templates(self) -> Tuple[List[Tuple[str, List[str]]], Optional[str]]:
        """List the team's templates as `(template_id, names)`, or an error string."""
        config = ConnectionConfig(**self.settings.api_params())
        client = get_api_client(config)
        try:
            response = get_templates.sync_detailed(client=client)
        except Exception as e:  # noqa: BLE001 - cleanup reporting only
            return [], repr(e)
        if response.status_code != 200:
            return [], f"HTTP {response.status_code}"
        if response.parsed is None or isinstance(response.parsed, Error):
            return [], "unexpected response body"
        templates = []
        for template in response.parsed:
            templates.append(
                (
                    template.template_id,
                    [*template.names, *template.aliases],
                )
            )
        return templates, None

    def _delete_template(self, target: str) -> Optional[str]:
        config = ConnectionConfig(**self.settings.api_params())
        client = get_api_client(config)
        last_error: Optional[str] = None
        for attempt in range(3):
            try:
                response = delete_templates_template_id.sync_detailed(
                    encode_path_param(target), client=client
                )
            except Exception as e:  # noqa: BLE001 - best-effort cleanup
                last_error = repr(e)
            else:
                if response.status_code in (200, 204, 404):
                    return None
                body = (
                    response.content.decode("utf-8", errors="replace")
                    if response.content
                    else ""
                )
                last_error = f"HTTP {response.status_code} {body}".strip()
                # A build still running can make the server refuse; retry briefly.
                if response.status_code not in (409, 429, 500):
                    return last_error
            if attempt < 2:
                time.sleep(5)
        return last_error


def wait_for_build_status(
    build_info: BuildInfo,
    settings: E2ESettings,
    timeout: float = 300,
    interval: float = 0.5,
) -> TemplateBuildStatusResponse:
    """Poll a background build until it is ready or fails."""
    deadline = time.monotonic() + timeout
    logs: List[LogEntry] = []
    last_status: Optional[TemplateBuildStatus] = None
    while time.monotonic() < deadline:
        status = Template.get_build_status(
            build_info, logs_offset=len(logs), **settings.api_params()
        )
        logs.extend(status.log_entries)
        last_status = status.status
        if status.status is TemplateBuildStatus.READY:
            status.log_entries = list(logs)
            return status
        if status.status is TemplateBuildStatus.ERROR:
            reason = status.reason.message if status.reason else "no reason given"
            tail = "\n".join(str(entry) for entry in logs[-20:])
            raise BuildException(f"build failed: {reason}\n{tail}".rstrip())
        time.sleep(interval)
    raise BuildException(
        f"build {build_info.build_id} did not finish in {timeout}s; "
        f"last status was {last_status}"
    )
