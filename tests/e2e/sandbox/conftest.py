"""
Fixtures for the sandbox e2e suite.

Every test in this directory is skipped unless an API key is configured,
see `tests/e2e/sandbox/README.md`.
"""

from typing import Optional

import pytest

from ucloud_sandbox import SandboxException

from ..support import E2ESettings, ResourceTracker, release


@pytest.fixture
def sandbox(tracker: ResourceTracker):
    """A fresh running sandbox, killed when the test ends."""
    return tracker.create_sandbox()


def _is_filesystem_only_unsupported(error: SandboxException) -> bool:
    text = str(error)
    return "filesystem-only snapshot" in text or "autoPauseMemory=false" in text


@pytest.fixture(scope="session")
def filesystem_only_snapshot_error(
    root_tracker: ResourceTracker, settings: E2ESettings
) -> Optional[str]:
    """None when the template supports filesystem-only snapshots, else the server's error.

    The current `system/base` template may be built on a Firecracker release
    without filesystem-only snapshot support; the create API rejects
    `autoPauseMemory=false` with a 400 in that case. Probe once so the two
    filesystem-only tests can skip with the server's explanation instead of
    failing.
    """
    tracker = root_tracker.child()
    try:
        try:
            sbx = tracker.create_sandbox(
                timeout=30,
                lifecycle={"on_timeout": {"action": "pause", "keep_memory": False}},
            )
        except SandboxException as e:
            if _is_filesystem_only_unsupported(e):
                return str(e)
            raise
        tracker.kill_sandbox(sbx)
        return None
    finally:
        release(tracker, settings)
