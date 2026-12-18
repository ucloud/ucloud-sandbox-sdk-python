"""
Fixtures for the template e2e suite.

Every test in this directory is skipped unless an API key is configured,
see `tests/e2e/template/README.md`.
"""

import pytest

from ..support import E2ESettings
from .support import TEMPLATE_TEST_TIMEOUT, TemplateTracker


def pytest_collection_modifyitems(items):
    for item in items:
        if "/tests/e2e/template/" not in item.nodeid.replace("\\", "/"):
            continue
        if item.get_closest_marker("timeout") is None:
            item.add_marker(pytest.mark.timeout(TEMPLATE_TEST_TIMEOUT))


@pytest.fixture(scope="session")
def template_tracker(settings: E2ESettings):
    """Builds templates with unique names and deletes them after the session."""
    tracker = TemplateTracker(settings)
    if settings.cleanup_stale:
        removed = tracker.cleanup_stale()
        if removed:
            print(f"\nremoved {len(removed)} stale e2e templates")
    yield tracker
    tracker.cleanup()
