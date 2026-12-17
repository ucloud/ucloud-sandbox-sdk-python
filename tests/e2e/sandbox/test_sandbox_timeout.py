"""Sandbox timeout and set_timeout behavior."""

import time

import pytest

from ucloud_sandbox import SandboxState

from ..support import sh
from .support import wait_until_gone

pytestmark = pytest.mark.sandbox


def test_set_timeout_extends_end_at(tracker):
    sbx = tracker.create_sandbox(timeout=60)
    before = sbx.get_info()
    assert before.state is SandboxState.RUNNING

    sbx.set_timeout(600)
    after = sbx.get_info()

    assert after.state is SandboxState.RUNNING
    assert after.end_at > before.end_at


def test_create_timeout_kills_sandbox(tracker, settings):
    sbx = tracker.create_sandbox(timeout=4)
    assert sbx.is_running()

    wait_until_gone(sbx.sandbox_id, settings)


def test_set_timeout_shortens_and_kills(tracker, settings):
    sbx = tracker.create_sandbox(timeout=600)
    assert sbx.is_running()

    sbx.set_timeout(3)
    wait_until_gone(sbx.sandbox_id, settings)


def test_set_timeout_shorten_then_lengthen(tracker, settings):
    sbx = tracker.create_sandbox(timeout=600)
    user = settings.sandbox_user

    sbx.set_timeout(6)
    time.sleep(1)
    sbx.set_timeout(60)
    time.sleep(7)

    assert sbx.is_running()
    assert sbx.get_info().state is SandboxState.RUNNING
    assert sh(sbx, "echo alive", user).stdout.strip() == "alive"
