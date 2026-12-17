"""Sandbox creation, metadata, listing, killing and client configuration."""

import datetime
from typing import Any, cast

import pytest

from ucloud_sandbox import (
    AsyncSandbox,
    AuthenticationException,
    InvalidArgumentException,
    Sandbox,
    SandboxNotFoundException,
    SandboxQuery,
    SandboxState,
    UCloudSandbox,
)

from ..support import eventually, sh, unique
from .support import wait_until_gone

pytestmark = pytest.mark.sandbox


def test_create_default(tracker):
    sbx = tracker.create_sandbox(timeout=120)

    assert sbx.sandbox_id
    assert sbx.is_running()

    info = sbx.get_info()
    assert info.sandbox_id == sbx.sandbox_id
    assert info.state is SandboxState.RUNNING
    assert info.template_id
    assert info.envd_version
    assert info.cpu_count > 0
    assert info.memory_mb > 0
    assert info.metadata == {}
    assert isinstance(info.started_at, datetime.datetime)
    assert isinstance(info.end_at, datetime.datetime)
    assert info.end_at > info.started_at


def test_create_with_timeout_metadata_and_envs(tracker, settings):
    marker = unique("meta")
    sbx = tracker.create_sandbox(
        timeout=120,
        metadata={"e2e": marker},
        envs={"E2E_ENV_VALUE": "from-create"},
    )

    info = sbx.get_info()
    assert info.metadata["e2e"] == marker
    lifetime = (info.end_at - info.started_at).total_seconds()
    assert 60 <= lifetime <= 180

    out = sh(sbx, 'printf %s "$E2E_ENV_VALUE"', settings.sandbox_user).stdout
    assert out == "from-create"


def test_create_with_explicit_template(tracker, settings):
    template = settings.template or Sandbox.default_template
    sbx = tracker.create_sandbox(timeout=60, template=template)
    assert sbx.is_running()
    assert sbx.commands.run("echo ok").stdout.strip() == "ok"


def test_list_with_metadata_query(tracker, settings, api):
    marker = unique("list")
    sbx = tracker.create_sandbox(metadata={"e2e-query": marker})

    def check():
        items = Sandbox.list(
            query=SandboxQuery(
                metadata={"e2e-query": marker},
                state=[SandboxState.RUNNING],
            ),
            limit=100,
            **api,
        ).next_items()
        assert any(item.sandbox_id == sbx.sandbox_id for item in items)

    eventually(check, timeout=30)


def test_kill_instance(tracker, settings, api):
    sbx = tracker.create_sandbox(timeout=120)
    sandbox_id = sbx.sandbox_id

    assert tracker.kill_sandbox(sbx) is True
    assert Sandbox.kill(sandbox_id, **api) is False

    with pytest.raises(SandboxNotFoundException):
        Sandbox.get_info(sandbox_id, **api)
    with pytest.raises(SandboxNotFoundException):
        Sandbox.connect(sandbox_id, **api)
    with pytest.raises(SandboxNotFoundException):
        Sandbox.set_timeout(sandbox_id, 30, **api)
    with pytest.raises(SandboxNotFoundException):
        Sandbox.pause(sandbox_id, **api)

    marker = unique("kill")
    sbx2 = tracker.create_sandbox(metadata={"e2e-query": marker})
    tracker.kill_sandbox(sbx2)
    wait_until_gone(sbx2.sandbox_id, settings)

    def not_listed():
        items = Sandbox.list(
            query=SandboxQuery(metadata={"e2e-query": marker}),
            limit=100,
            **api,
        ).next_items()
        assert sbx2.sandbox_id not in {item.sandbox_id for item in items}

    eventually(not_listed, timeout=30)


def test_kill_by_id(tracker, settings):
    sbx = tracker.create_sandbox(timeout=120)
    sandbox_id = sbx.sandbox_id

    assert Sandbox.kill(sandbox_id, **settings.api_params()) is True
    # Already gone; the tracker only needs to drop it.
    assert tracker.kill_sandbox(sbx) is False
    wait_until_gone(sandbox_id, settings)


def test_invalid_api_key_rejected(settings):
    params = settings.api_params_with_key("invalid-e2e-key")
    with pytest.raises(AuthenticationException):
        Sandbox.create(timeout=30, **params)
    with pytest.raises(AuthenticationException):
        Sandbox.list(**params).next_items()


def test_bound_client(tracker, settings):
    client = UCloudSandbox(**settings.api_params())
    sbx = client.Sandbox.create(timeout=60)
    tracker.sandboxes.append(sbx)

    assert sbx.is_running()
    assert sbx.commands.run("echo bound").stdout.strip() == "bound"
    info = client.Sandbox.get_info(sbx.sandbox_id)
    assert info.sandbox_id == sbx.sandbox_id


@pytest.mark.parametrize(
    "lifecycle",
    [
        {"on_timeout": "kill", "auto_resume": True},
        {"on_timeout": {"action": "kill", "keep_memory": False}},
        {"on_timeout": {"action": "pause", "keep_memory": False}, "auto_resume": True},
        {"on_timeout": "bogus"},
    ],
    ids=["auto-resume-on-kill", "keep-memory-on-kill", "fs-only-auto-resume", "bad-action"],
)
def test_invalid_lifecycle_rejected_client_side(lifecycle):
    with pytest.raises(InvalidArgumentException):
        Sandbox.create(timeout=10, lifecycle=cast(Any, lifecycle))


@pytest.mark.asyncio
async def test_async_sandbox_lifecycle(settings):
    api = settings.api_params()
    sbx = await AsyncSandbox.create(timeout=60, **api)
    try:
        assert await sbx.is_running()

        result = await sbx.commands.run("echo async")
        assert result.exit_code == 0
        assert result.stdout.strip() == "async"

        await sbx.files.write("/tmp/async.txt", "hello async")
        assert await sbx.files.read("/tmp/async.txt") == "hello async"

        await sbx.set_timeout(60)
        assert (await sbx.get_info()).state is SandboxState.RUNNING

        assert await sbx.pause() is True
        assert (await sbx.get_info()).state is SandboxState.PAUSED
        assert await sbx.is_running() is False

        await sbx.connect()
        assert await sbx.is_running()
        assert await sbx.files.read("/tmp/async.txt") == "hello async"
    finally:
        try:
            await sbx.kill()
        except Exception:  # noqa: BLE001 - best effort cleanup
            pass
