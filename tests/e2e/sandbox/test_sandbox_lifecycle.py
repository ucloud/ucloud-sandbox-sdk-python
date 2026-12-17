"""Lifecycle configuration: auto-pause on timeout, memory/fs-only snapshots, auto-resume."""

from typing import Any, cast

import httpx
import pytest

from ucloud_sandbox import SandboxState

from ..support import sh, unique
from .support import (
    kill_command_quietly,
    persistent_path,
    read_boot_id,
    require_filesystem_only_snapshots,
    resume_with_retry,
    start_http_server,
    wait_for_http_status,
    wait_for_state,
)

pytestmark = pytest.mark.sandbox


def test_auto_pause_without_auto_resume_requires_connect(tracker, settings):
    sbx = tracker.create_sandbox(
        timeout=3,
        lifecycle={"on_timeout": "pause", "auto_resume": False},
    )
    sandbox_id = sbx.sandbox_id

    info = wait_for_state(sandbox_id, SandboxState.PAUSED, settings)
    assert info.state is SandboxState.PAUSED
    assert info.lifecycle is not None
    assert info.lifecycle["on_timeout"] == "pause"
    assert info.lifecycle["auto_resume"] is False
    assert sbx.is_running() is False

    resume_with_retry(sandbox_id, settings, instance=sbx)
    wait_for_state(sandbox_id, SandboxState.RUNNING, settings)
    assert sbx.is_running()


def test_auto_pause_default_keep_memory_restores_memory(tracker, settings):
    user = settings.sandbox_user
    marker = unique("keep-memory")
    path = "/tmp/e2e-keep-memory.txt"
    sbx = tracker.create_sandbox(
        timeout=3,
        lifecycle=cast(
            Any, {"on_timeout": {"action": "pause", "keep_memory": None}}
        ),
    )
    sbx.files.write(path, marker, user=user)
    boot_before = read_boot_id(sbx, user)

    wait_for_state(sbx.sandbox_id, SandboxState.PAUSED, settings)
    resumed = resume_with_retry(sbx.sandbox_id, settings, instance=sbx)

    assert resumed.is_running()
    assert resumed.files.read(path, user=user) == marker
    assert read_boot_id(resumed, user) == boot_before


def test_auto_pause_filesystem_only_cold_boots(
    tracker, settings, filesystem_only_snapshot_error
):
    require_filesystem_only_snapshots(filesystem_only_snapshot_error)
    user = settings.sandbox_user
    marker = unique("fs-only")
    sbx = tracker.create_sandbox(
        timeout=3,
        lifecycle={"on_timeout": {"action": "pause", "keep_memory": False}},
    )
    path = persistent_path(sbx, user, "e2e-fs-only.txt")
    sbx.files.write(path, marker, user=user)
    boot_before = read_boot_id(sbx, user)

    wait_for_state(sbx.sandbox_id, SandboxState.PAUSED, settings)
    resumed = resume_with_retry(sbx.sandbox_id, settings, timeout=120, instance=sbx)

    assert resumed.is_running()
    assert resumed.files.read(path, user=user) == marker
    assert read_boot_id(resumed, user) != boot_before


@pytest.mark.timeout(180)
def test_auto_resume_wakes_on_http_request(tracker, settings):
    user = settings.sandbox_user
    port = 8000
    sbx = tracker.create_sandbox(
        timeout=5,
        lifecycle={"on_timeout": "pause", "auto_resume": True},
    )
    handle = start_http_server(sbx, settings, port=port)
    try:
        wait_for_state(sbx.sandbox_id, SandboxState.PAUSED, settings)

        url = sbx.get_url(port)
        with httpx.Client(timeout=10.0) as client:
            response = wait_for_http_status(
                client, url, 200, timeout=settings.state_timeout
            )
        assert response.status_code == 200

        wait_for_state(sbx.sandbox_id, SandboxState.RUNNING, settings)
        assert sbx.is_running()
        assert sh(sbx, "echo resumed", user).stdout.strip() == "resumed"
    finally:
        kill_command_quietly(handle)
