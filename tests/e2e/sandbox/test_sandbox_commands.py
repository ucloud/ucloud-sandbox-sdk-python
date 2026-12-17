"""Command execution: exit codes, env, cwd, streaming, background, stdin, timeout."""

import pytest

from ucloud_sandbox import CommandExitException, SandboxException, TimeoutException

from ..support import eventually, sh
from .support import kill_command_quietly

pytestmark = pytest.mark.sandbox


def test_run_stdout_stderr_and_exit_code(sandbox, settings):
    result = sandbox.commands.run(
        "printf 'hello\\n'; printf 'oops\\n' >&2", user=settings.sandbox_user
    )
    assert result.exit_code == 0
    assert result.stdout == "hello\n"
    assert result.stderr == "oops\n"


def test_nonzero_exit_raises(sandbox, settings):
    with pytest.raises(CommandExitException) as exc:
        sandbox.commands.run(
            "echo before; echo bad >&2; exit 7", user=settings.sandbox_user
        )
    assert exc.value.exit_code == 7
    assert exc.value.stdout == "before\n"
    assert exc.value.stderr == "bad\n"


def test_envs_and_cwd(sandbox, settings):
    result = sandbox.commands.run(
        'printf "%s\\n%s\\n" "$(pwd)" "$E2E_COMMAND_VAR"',
        cwd="/tmp",
        envs={"E2E_COMMAND_VAR": "value"},
        user=settings.sandbox_user,
    )
    assert result.stdout.splitlines() == ["/tmp", "value"]


def test_streaming_callbacks(sandbox, settings):
    stdout, stderr = [], []
    result = sandbox.commands.run(
        "printf 'a\\nb\\n'; printf 'warn\\n' >&2",
        on_stdout=stdout.append,
        on_stderr=stderr.append,
        user=settings.sandbox_user,
    )
    assert result.exit_code == 0
    assert "".join(stdout) == "a\nb\n"
    assert "".join(stderr) == "warn\n"


def test_command_timeout(sandbox, settings):
    with pytest.raises(TimeoutException):
        sandbox.commands.run("sleep 10", timeout=1, user=settings.sandbox_user)


def test_background_list_and_kill(sandbox, settings):
    handle = sandbox.commands.run(
        "sleep 60", background=True, timeout=60, user=settings.sandbox_user
    )
    pid = handle.pid
    try:
        assert any(p.pid == pid for p in sandbox.commands.list())

        assert handle.kill() is True

        eventually(
            lambda: _assert_not_listed(sandbox, pid),
            timeout=10,
            interval=0.5,
        )
        assert (
            sh(sandbox, f"kill -0 {pid}", settings.sandbox_user, check=False).exit_code
            != 0
        )
    finally:
        kill_command_quietly(handle)

    assert sandbox.commands.kill(999_999) is False


def test_send_stdin_and_close(sandbox):
    handle = sandbox.commands.run(
        "cat", background=True, stdin=True, timeout=30
    )
    try:
        handle.send_stdin("hello stdin\n")
        handle.close_stdin()
        result = handle.wait()
        assert result.exit_code == 0
        assert result.stdout == "hello stdin\n"
    finally:
        kill_command_quietly(handle)


def test_connect_to_running_command(sandbox, settings):
    handle = sandbox.commands.run(
        "sleep 60", background=True, timeout=60, user=settings.sandbox_user
    )
    pid = handle.pid
    connected = None
    try:
        handle.disconnect()
        connected = sandbox.commands.connect(pid, timeout=30)
        assert sandbox.commands.kill(pid) is True
        with pytest.raises((CommandExitException, SandboxException)):
            connected.wait()
    finally:
        kill_command_quietly(handle)
        kill_command_quietly(connected)


def _assert_not_listed(sandbox, pid: int) -> None:
    assert all(p.pid != pid for p in sandbox.commands.list())
