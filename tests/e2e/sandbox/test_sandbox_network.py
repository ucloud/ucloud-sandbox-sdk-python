"""Network configuration: egress allow/deny, update_network, public traffic, mask host."""

import httpx
import pytest

from ucloud_sandbox import SandboxState

from ..support import eventually, q
from .support import (
    external_reachable,
    kill_command_quietly,
    wait_for_http_status,
)

pytestmark = pytest.mark.sandbox


def _expect_reachable(sbx, settings, ip: str, expected: bool, timeout: float = 20):
    user = settings.sandbox_user

    def check():
        reachable = external_reachable(sbx, ip, user)
        if expected:
            assert reachable, f"expected {ip} to be reachable from the sandbox"
        else:
            assert not reachable, f"expected {ip} to be blocked from the sandbox"

    eventually(check, timeout=timeout, interval=1)


def _baseline(tracker, settings):
    """A default sandbox to test whether the configured target IPs are reachable."""
    return tracker.create_sandbox(timeout=60)


def _require_targets(tracker, settings, *, need_blocked_ip: bool = False):
    baselines = _baseline(tracker, settings)
    try:
        allowed_ok = external_reachable(
            baselines, settings.network_allowed_ip, settings.sandbox_user
        )
        blocked_ok = external_reachable(
            baselines, settings.network_blocked_ip, settings.sandbox_user
        )
    finally:
        tracker.kill_sandbox(baselines)

    if not allowed_ok:
        pytest.skip(
            f"baseline: {settings.network_allowed_ip} is not reachable from a "
            "default sandbox in this environment; adjust "
            "--e2e-network-allowed-ip / --e2e-network-blocked-ip"
        )
    if need_blocked_ip and not blocked_ok:
        pytest.skip(
            f"baseline: {settings.network_blocked_ip} is not reachable from a "
            "default sandbox in this environment; adjust "
            "--e2e-network-allowed-ip / --e2e-network-blocked-ip"
        )


def test_create_with_deny_out_blocks_specific_ip(tracker, settings):
    _require_targets(tracker, settings, need_blocked_ip=True)
    allowed = settings.network_allowed_ip
    blocked = settings.network_blocked_ip

    sbx = tracker.create_sandbox(
        timeout=60,
        network={"deny_out": [blocked]},
    )
    _expect_reachable(sbx, settings, allowed, True)
    _expect_reachable(sbx, settings, blocked, False)


def test_create_allow_out_takes_precedence_over_deny_all(tracker, settings):
    _require_targets(tracker, settings)
    allowed = settings.network_allowed_ip
    blocked = settings.network_blocked_ip

    sbx = tracker.create_sandbox(
        timeout=60,
        network={
            "allow_out": [allowed],
            "deny_out": lambda ctx: [ctx.all_traffic],
        },
    )
    _expect_reachable(sbx, settings, allowed, True)
    _expect_reachable(sbx, settings, blocked, False)


def test_deny_all_traffic(tracker, settings):
    _require_targets(tracker, settings)

    sbx = tracker.create_sandbox(
        timeout=60,
        network={"deny_out": lambda ctx: [ctx.all_traffic]},
    )
    _expect_reachable(sbx, settings, settings.network_allowed_ip, False)
    _expect_reachable(sbx, settings, settings.network_blocked_ip, False)


def test_allow_internet_access_false(tracker, settings):
    _require_targets(tracker, settings)

    sbx = tracker.create_sandbox(timeout=60, allow_internet_access=False)
    _expect_reachable(sbx, settings, settings.network_allowed_ip, False)
    assert sbx.get_info().allow_internet_access is False


def test_update_network_applies_and_clears_rules(tracker, settings):
    _require_targets(tracker, settings)
    allowed = settings.network_allowed_ip
    sbx = tracker.create_sandbox(timeout=120)
    _expect_reachable(sbx, settings, allowed, True)

    sbx.update_network({"deny_out": [allowed]})
    _expect_reachable(sbx, settings, allowed, False)

    sbx.update_network({})
    _expect_reachable(sbx, settings, allowed, True)


def test_update_network_allow_internet_access(tracker, settings):
    _require_targets(tracker, settings)
    allowed = settings.network_allowed_ip
    sbx = tracker.create_sandbox(timeout=120)
    _expect_reachable(sbx, settings, allowed, True)

    sbx.update_network({"allow_internet_access": False})
    _expect_reachable(sbx, settings, allowed, False)

    sbx.update_network({"allow_internet_access": True})
    _expect_reachable(sbx, settings, allowed, True)


def test_allow_public_traffic_false_requires_token(tracker, settings):
    port = 8000
    sbx = tracker.create_sandbox(
        timeout=120,
        secure=True,
        network={"allow_public_traffic": False},
    )
    assert sbx.traffic_access_token is not None

    handle = sbx.commands.run(
        f"python3 -m http.server {port}",
        background=True,
        user=settings.sandbox_user,
        timeout=0,
    )
    try:
        url = sbx.get_url(port)
        with httpx.Client(timeout=5.0) as client:
            response = wait_for_http_status(client, url, 403)
            assert response.status_code == 403

            response = wait_for_http_status(
                client,
                url,
                200,
                headers={"E2B-Traffic-Access-Token": sbx.traffic_access_token},
            )
            assert response.status_code == 200
    finally:
        kill_command_quietly(handle)


def test_allow_public_traffic_true(tracker, settings):
    port = 8000
    sbx = tracker.create_sandbox(
        timeout=120,
        network={"allow_public_traffic": True},
    )
    handle = sbx.commands.run(
        f"python3 -m http.server {port}",
        background=True,
        user=settings.sandbox_user,
        timeout=0,
    )
    try:
        url = sbx.get_url(port)
        with httpx.Client(timeout=5.0) as client:
            response = wait_for_http_status(client, url, 200)
            assert response.status_code == 200
    finally:
        kill_command_quietly(handle)


def test_network_info_reflects_config(tracker):
    sbx = tracker.create_sandbox(
        timeout=60,
        network={"https_ports": [8443], "allow_public_traffic": False},
    )
    info = sbx.get_info()
    assert info.network is not None
    assert info.network.get("https_ports") == [8443]
    assert info.network.get("allow_public_traffic") is False
    assert info.state is SandboxState.RUNNING


def test_mask_request_host(tracker, settings):
    user = settings.sandbox_user
    port = 8000
    headers_file = "/tmp/e2e-headers.txt"
    sbx = tracker.create_sandbox(
        timeout=120,
        network={"mask_request_host": "custom-host.example.com:${PORT}"},
    )

    script = f"""
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        with open({headers_file!r}, "w") as f:
            for k, v in self.headers.items():
                f.write(k + ": " + v + "\\n")
        self.send_response(200)
        self.end_headers()
    def log_message(self, *args):
        pass
http.server.HTTPServer(("0.0.0.0", {port}), H).serve_forever()
"""
    handle = sbx.commands.run(
        f"python3 -c {q(script)}",
        background=True,
        user=user,
        timeout=0,
    )
    try:
        url = sbx.get_url(port)
        with httpx.Client(timeout=5.0) as client:
            response = wait_for_http_status(client, url, 200)
            assert response.status_code == 200

        captured = sbx.files.read(headers_file, user=user)
        assert "custom-host.example.com" in captured
        assert str(port) in captured
    finally:
        kill_command_quietly(handle)
