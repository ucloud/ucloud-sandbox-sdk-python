"""
Helpers for the sandbox e2e suite.
"""

import time
from typing import Dict, Optional

import httpx
import pytest

from ucloud_sandbox import (
    CommandHandle,
    Sandbox,
    SandboxException,
    SandboxInfo,
    SandboxNotFoundException,
    SandboxState,
)

from ..support import E2ESettings, q, sh


def wait_for_state(
    sandbox_id: str,
    state: SandboxState,
    settings: E2ESettings,
    timeout: Optional[float] = None,
) -> SandboxInfo:
    """Poll sandbox info until it reaches `state`."""
    deadline = time.monotonic() + (timeout or settings.state_timeout)
    last_state: Optional[SandboxState] = None
    while time.monotonic() < deadline:
        try:
            info = Sandbox.get_info(sandbox_id, **settings.api_params())
        except SandboxNotFoundException:
            pytest.fail(
                f"sandbox {sandbox_id} disappeared while waiting for state {state}"
            )
        last_state = info.state
        if last_state == state:
            return info
        time.sleep(0.5)
    pytest.fail(
        f"sandbox {sandbox_id} did not reach state {state}; last state was {last_state}"
    )


def wait_until_gone(
    sandbox_id: str,
    settings: E2ESettings,
    timeout: Optional[float] = None,
) -> None:
    """Poll sandbox info until the sandbox no longer exists."""
    deadline = time.monotonic() + (timeout or settings.state_timeout)
    while time.monotonic() < deadline:
        try:
            Sandbox.get_info(sandbox_id, **settings.api_params())
        except SandboxNotFoundException:
            return
        except SandboxException as e:
            if e.status_code == 404:
                return
            raise
        time.sleep(0.5)
    pytest.fail(f"sandbox {sandbox_id} still exists after {timeout or settings.state_timeout}s")


def wait_for_http_status(
    client: httpx.Client,
    url: str,
    status: int,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 60,
) -> httpx.Response:
    """Request `url` from the host until it returns `status`."""
    deadline = time.monotonic() + timeout
    last_status: Optional[int] = None
    last_error: Optional[Exception] = None
    while time.monotonic() < deadline:
        try:
            response = client.get(url, headers=headers, follow_redirects=True)
        except httpx.HTTPError as e:
            last_error = e
        else:
            last_status = response.status_code
            if response.status_code == status:
                return response
        time.sleep(1)
    pytest.fail(
        f"{url} did not return {status}; last status={last_status}, last error={last_error!r}"
    )


def start_http_server(
    sbx: Sandbox,
    settings: E2ESettings,
    port: int = 8000,
) -> CommandHandle:
    return sbx.commands.run(
        f"python3 -m http.server {port}",
        background=True,
        user=settings.sandbox_user,
        timeout=0,
    )


def kill_command_quietly(handle: Optional[CommandHandle]) -> None:
    if handle is None:
        return
    try:
        handle.kill()
    except Exception:  # noqa: BLE001 - best effort cleanup
        pass
    try:
        handle.disconnect()
    except Exception:  # noqa: BLE001 - best effort cleanup
        pass


def external_reachable(
    sbx: Sandbox,
    ip: str,
    user: str,
    port: int = 443,
    connect_timeout: int = 3,
) -> bool:
    """Whether the sandbox can open a TLS connection to `ip:port`."""
    url = f"https://{ip}:{port}"
    result = sh(
        sbx,
        f"curl -sS -o /dev/null --connect-timeout {connect_timeout} "
        f"--max-time {connect_timeout + 3} -k {q(url)}",
        user=user,
        timeout=connect_timeout + 10,
        check=False,
    )
    return result.exit_code == 0


def read_boot_id(sbx: Sandbox, user: str) -> str:
    return sbx.files.read("/proc/sys/kernel/random/boot_id", user=user).strip()


def persistent_path(sbx: Sandbox, user: str, filename: str) -> str:
    """A file path under the user's home dir, on the persistent root filesystem."""
    home = sh(sbx, 'printf %s "$HOME"', user).stdout.strip()
    base = home if home and home != "/" else "/var/tmp"
    return f"{base.rstrip('/')}/{filename}"


def require_filesystem_only_snapshots(error: Optional[str]) -> None:
    if error:
        pytest.skip(
            "filesystem-only snapshots are not supported by the current template: "
            f"{error}"
        )


def resume_with_retry(
    sandbox_id: str,
    settings: E2ESettings,
    timeout: Optional[int] = None,
    instance: Optional[Sandbox] = None,
):
    """Connect to a paused sandbox, retrying a transient placement timeout."""
    params = {**settings.api_params(), "request_timeout": 120}
    for attempt in range(2):
        try:
            if instance is not None:
                return instance.connect(timeout=timeout, **params)
            return Sandbox.connect(sandbox_id, timeout=timeout, **params)
        except SandboxException as e:
            if attempt == 0 and "placement timed out" in str(e):
                time.sleep(2)
                continue
            raise
