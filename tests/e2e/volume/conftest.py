"""
Fixtures for the volume e2e suite.

Every test in this directory is skipped unless an API key is configured,
see `tests/e2e/volume/README.md`.
"""

import warnings
import pytest

from ucloud_sandbox import AsyncVolume, Volume

from ..support import E2ESettings, ResourceTracker, load_settings, release
from .support import PERF_RESULTS


def pytest_collection_modifyitems(config, items):
    settings = load_settings(config)
    if settings is None:
        return
    for item in items:
        if "tests/e2e/volume/" not in item.nodeid.replace("\\", "/"):
            continue
        if "capacity" in item.keywords:
            # Capacity tests wait for asynchronous quota updates several times.
            item.add_marker(pytest.mark.timeout(5 * settings.quota_timeout + 300))


@pytest.fixture(scope="session", autouse=True)
def check_project_volumes(settings: E2ESettings, root_tracker: ResourceTracker):
    existing = root_tracker.count_project_volumes()
    if existing + 3 > settings.max_volumes:
        # Tests hold up to 3 volumes at once (module volume + 2 per test).
        warnings.warn(
            f"the project already has {existing} volumes and the limit is "
            f"{settings.max_volumes}; tests that create volumes may fail"
        )


@pytest.fixture(scope="module")
def shared_volume(root_tracker: ResourceTracker, settings: E2ESettings, request):
    """One volume per test module; tests work in their own sub-directory."""
    t = root_tracker.child()
    yield t.create_volume(request.module.__name__.rsplit(".", 1)[-1])
    release(t, settings)


@pytest.fixture
def volume(tracker: ResourceTracker, request) -> Volume:
    """A fresh 1 GiB volume for a single test."""
    return tracker.create_volume(request.node.name)


@pytest.fixture
def workdir(shared_volume: Volume, request) -> str:
    """An empty directory inside `shared_volume`, unique to this test."""
    path = f"t/{request.node.name}"[:200]
    shared_volume.make_dir(path, create_parents=True)
    return path


@pytest.fixture
def async_volume(volume: Volume, settings: E2ESettings) -> AsyncVolume:
    return AsyncVolume(volume.volume_id, volume.name, **settings.api_params())


@pytest.fixture
def perf_record(pytestconfig):
    """Add a row to the perf table: `perf_record(scenario, metric, value, unit, detail)`."""

    def record(scenario: str, metric: str, value: float, unit: str, detail: str = ""):
        pytestconfig.stash[PERF_RESULTS].append(
            {
                "scenario": scenario,
                "metric": metric,
                "value": float(value),
                "unit": unit,
                "detail": detail,
            }
        )

    return record
