"""
Fixtures shared by all e2e suites (volume, sandbox and template).

Every test under `tests/e2e/` is skipped unless an API key is configured and
the e2e path is selected, see `tests/e2e/volume/README.md`,
`tests/e2e/sandbox/README.md` and `tests/e2e/template/README.md`.
"""

from typing import Any, Dict, Iterator

import pytest

from .support import (
    E2ESettings,
    ResourceTracker,
    load_settings,
    release,
)


def pytest_collection_modifyitems(config, items):
    settings = load_settings(config)
    skip_all = pytest.mark.skip(
        reason="e2e disabled: set UCLOUD_SANDBOX_API_KEY and select tests/e2e (or pass --e2e)"
    )
    skip_slow = pytest.mark.skip(reason="slow test, enable with --e2e-slow")
    for item in items:
        if "tests/e2e/" not in item.nodeid.replace("\\", "/"):
            continue
        item.add_marker(pytest.mark.e2e)
        if settings is None:
            item.add_marker(skip_all)
            continue
        if "slow" in item.keywords and not settings.slow:
            item.add_marker(skip_slow)


@pytest.fixture(scope="session")
def settings(pytestconfig) -> E2ESettings:
    value = load_settings(pytestconfig)
    if value is None:
        raise pytest.skip.Exception("e2e disabled")
    return value


@pytest.fixture(scope="session")
def root_tracker(settings: E2ESettings) -> Iterator[ResourceTracker]:
    t = ResourceTracker(settings)
    if settings.cleanup_stale:
        removed = t.cleanup_stale()
        if removed:
            print(f"\nremoved {len(removed)} stale e2e volumes")
    yield t
    release(t, settings)


@pytest.fixture
def tracker(root_tracker: ResourceTracker, settings: E2ESettings):
    """Per-test tracker: volumes and sandboxes are released when the test ends."""
    t = root_tracker.child()
    yield t
    release(t, settings)


@pytest.fixture
def api(settings: E2ESettings) -> Dict[str, Any]:
    """Connection params to pass to control-plane calls."""
    return settings.api_params()
