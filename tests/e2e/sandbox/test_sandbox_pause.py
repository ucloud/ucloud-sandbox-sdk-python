"""Pause and resume: state transitions, file/process retention, cold boot."""

import pytest

from ucloud_sandbox import Sandbox, SandboxQuery, SandboxState

from ..support import eventually, unique
from .support import (
    kill_command_quietly,
    persistent_path,
    read_boot_id,
    require_filesystem_only_snapshots,
    resume_with_retry,
    wait_for_state,
    wait_until_gone,
)

pytestmark = pytest.mark.sandbox


def test_pause_and_resume_preserves_files_and_processes(sandbox, settings):
    user = settings.sandbox_user
    marker = unique("pause")
    path = "/tmp/e2e-pause.txt"
    sandbox.files.write(path, marker, user=user)

    handle = sandbox.commands.run("sleep 300", background=True, timeout=0, user=user)
    pid = handle.pid
    handle.disconnect()
    try:
        assert sandbox.pause() is True

        info = wait_for_state(sandbox.sandbox_id, SandboxState.PAUSED, settings)
        assert info.state is SandboxState.PAUSED
        assert sandbox.pause() is False  # already paused
        assert sandbox.is_running() is False

        resumed = resume_with_retry(
            sandbox.sandbox_id, settings, instance=sandbox
        )
        assert resumed.sandbox_id == sandbox.sandbox_id
        assert sandbox.is_running()

        assert sandbox.files.read(path, user=user) == marker
        assert any(p.pid == pid for p in sandbox.commands.list())
    finally:
        kill_command_quietly(handle)


def test_pause_and_connect_static_methods(tracker, settings, api):
    user = settings.sandbox_user
    marker = unique("static")
    path = "/tmp/e2e-static.txt"
    sbx = tracker.create_sandbox(
        timeout=120, metadata={"e2e-query": marker}
    )
    sbx.files.write(path, marker, user=user)
    sandbox_id = sbx.sandbox_id

    assert Sandbox.pause(sandbox_id, **api) is True
    info = wait_for_state(sandbox_id, SandboxState.PAUSED, settings)
    assert info.state is SandboxState.PAUSED

    def listed_as_paused():
        items = Sandbox.list(
            query=SandboxQuery(
                metadata={"e2e-query": marker},
                state=[SandboxState.PAUSED],
            ),
            limit=100,
            **api,
        ).next_items()
        assert sandbox_id in {item.sandbox_id for item in items}

    eventually(listed_as_paused, timeout=30)

    resumed = Sandbox.connect(sandbox_id, **api)
    assert resumed.sandbox_id == sandbox_id
    assert resumed.is_running()
    assert resumed.files.read(path, user=user) == marker


def test_pause_keep_memory_false_cold_boots(
    sandbox, settings, filesystem_only_snapshot_error
):
    require_filesystem_only_snapshots(filesystem_only_snapshot_error)
    user = settings.sandbox_user
    marker = unique("cold")
    path = persistent_path(sandbox, user, "e2e-cold-boot.txt")
    sandbox.files.write(path, marker, user=user)
    boot_before = read_boot_id(sandbox, user)

    assert sandbox.pause(keep_memory=False) is True
    wait_for_state(sandbox.sandbox_id, SandboxState.PAUSED, settings)

    resumed = resume_with_retry(sandbox.sandbox_id, settings, instance=sandbox)
    assert resumed.is_running()
    assert resumed.files.read(path, user=user) == marker
    assert read_boot_id(resumed, user) != boot_before


def test_kill_paused_sandbox(tracker, settings):
    sbx = tracker.create_sandbox(timeout=120)
    assert sbx.pause() is True
    wait_for_state(sbx.sandbox_id, SandboxState.PAUSED, settings)

    assert tracker.kill_sandbox(sbx) is True
    wait_until_gone(sbx.sandbox_id, settings)
