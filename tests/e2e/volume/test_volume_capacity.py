"""
Capacity limits: usage accounting, writes beyond the limit, resize.

Capacity is enforced asynchronously through quotas, so:

- usage is only visible through the API (`df` inside a sandbox shows the NFS
  export, not the quota) and lags behind writes;
- a write past the limit may succeed for a while (temporary overcommit)
  before the quota blocks further writes.

The tests therefore never require an immediate failure. They require that the
API eventually reports the usage, and that writes are eventually blocked once
the volume is over its limit. The wait is `--e2e-quota-timeout` seconds.
"""

import io
import secrets

import pytest

from ucloud_sandbox import NotEnoughSpaceException, Volume, VolumeException

from .support import GiB, MiB, PatternReader, eventually, q, sh

pytestmark = pytest.mark.capacity

NO_SPACE_MARKERS = ("no space", "quota", "enospc", "edquot")
POLL_INTERVAL = 10

# The quota may stop writes just below the limit (observed 0.9996 of 1 GiB).
FULL_TOLERANCE_GIB = 0.01

# Fill a little more than 1 GiB so the volume is over a 1 GiB limit.
OVER_1_GIB_MIB = 1100
# Small API uploads used to probe the quota; gray has little bandwidth.
PROBE_SIZE = 256 * 1024


def _dd(path: str, mib: int, source: str = "/dev/urandom") -> str:
    # Random data so a compressing or deduplicating backend still counts it;
    # conv=fsync makes write errors surface on this command.
    return f"dd if={source} of={q(path)} bs=1M count={mib} conv=fsync 2>&1"


def _is_space_error(result) -> bool:
    text = (result.stdout + result.stderr).lower()
    return result.exit_code != 0 and any(m in text for m in NO_SPACE_MARKERS)


def _assert_ok(result) -> None:
    assert result.exit_code == 0, result.stdout + result.stderr


def _assert_space_error(exc: BaseException) -> None:
    text = str(exc)
    assert isinstance(exc, NotEnoughSpaceException) or text.startswith(
        ("413:", "507:")
    ), f"{type(exc).__name__}: {text}"


def _fill(sbx, settings, path: str, mib: int):
    """Write `mib` MiB; with overcommit this may succeed or fail part way."""
    result = sh(sbx, _dd(path, mib), settings.sandbox_user, timeout=900, check=False)
    assert result.exit_code == 0 or _is_space_error(result), (
        result.stdout + result.stderr
    )
    return result


def _usage(vol, api):
    return Volume.get_info(vol.volume_id, **api)


def _wait_usage_at_least(vol, api, settings, gib: float):
    def check():
        info = _usage(vol, api)
        assert info.used_size_gib is not None and info.used_size_gib >= gib, (
            f"usage {info.used_size_gib} GiB has not reached {gib} GiB yet; "
            "raise --e2e-quota-timeout if the server is just slow"
        )
        return info

    return eventually(check, settings.quota_timeout, POLL_INTERVAL)


def _wait_sandbox_blocked(sbx, settings) -> None:
    """Wait until the quota blocks new writes from the sandbox."""
    user, mnt = settings.sandbox_user, settings.mount_path

    def check():
        probe = f"{mnt}/quota-probe-{secrets.token_hex(3)}.bin"
        result = sh(sbx, _dd(probe, 8), user, check=False)
        assert _is_space_error(result), (
            "write still accepted, quota not enforced yet; "
            "raise --e2e-quota-timeout if the server is just slow"
        )

    eventually(check, settings.quota_timeout, POLL_INTERVAL)


def _wait_sandbox_writable(sbx, settings, mib: int) -> None:
    user, mnt = settings.sandbox_user, settings.mount_path

    def check():
        path = f"{mnt}/writable-{secrets.token_hex(3)}.bin"
        _assert_ok(sh(sbx, _dd(path, mib), user, timeout=900, check=False))

    eventually(check, settings.quota_timeout, POLL_INTERVAL)


@pytest.mark.sandbox
def test_usage_tracks_writes(tracker, settings, api):
    """Write in a sandbox (fast, in-region), read usage and delete via the API."""
    user, mnt = settings.sandbox_user, settings.mount_path
    vol = tracker.create_volume("usage")
    sbx = tracker.create_sandbox({mnt: vol})
    sh(sbx, _dd(f"{mnt}/part.bin", 128), user, timeout=300)

    info = _wait_usage_at_least(vol, api, settings, 0.1)
    assert info.total_size_gib == 1
    assert info.used_size_gib is not None and info.available_size_gib is not None
    assert info.used_size_gib <= 0.2
    assert abs(info.used_size_gib + info.available_size_gib - 1) < 0.01

    vol.remove("part.bin")

    def shrank():
        used = _usage(vol, api).used_size_gib
        assert used is not None and used < 0.05, f"usage still {used} GiB"

    eventually(shrank, settings.quota_timeout, POLL_INTERVAL)


@pytest.mark.sandbox
def test_write_beyond_1_gib_is_blocked_then_resize(tracker, settings, api):
    """Fill a 1 GiB volume past its limit once, then check every consequence.

    Filling happens inside the sandbox (in-region, fast); the API only uploads
    small probes, so the test does not depend on the client's bandwidth.
    """
    user, mnt = settings.sandbox_user, settings.mount_path
    vol = tracker.create_volume("over-1g")
    assert vol.total_size_gib == 1
    vol.write_file("existing.txt", "keep me")
    sbx = tracker.create_sandbox({mnt: vol})

    _fill(sbx, settings, f"{mnt}/fill.bin", OVER_1_GIB_MIB)

    # Overcommit is allowed, but the API must catch up and the quota must
    # eventually stop further writes from the sandbox ...
    _wait_usage_at_least(vol, api, settings, 1.0 - FULL_TOLERANCE_GIB)
    _wait_sandbox_blocked(sbx, settings)

    # ... and through the content API.
    def upload_rejected():
        try:
            vol.write_file(
                f"upload-{secrets.token_hex(3)}.bin",
                io.BufferedReader(PatternReader(PROBE_SIZE)),
            )
        except (NotEnoughSpaceException, VolumeException) as e:
            _assert_space_error(e)
            return
        raise AssertionError("upload still accepted, quota not enforced yet")

    eventually(upload_rejected, settings.quota_timeout, POLL_INTERVAL)

    # A rejected overwrite leaves the existing file unchanged.
    with pytest.raises((NotEnoughSpaceException, VolumeException)) as exc:
        vol.write_file(
            "existing.txt", io.BufferedReader(PatternReader(PROBE_SIZE)), force=True
        )
    _assert_space_error(exc.value)
    assert vol.read_file("existing.txt") == "keep me"

    # Data written before the block stays readable.
    # `du` in the sandbox is the reference for how much data landed. The
    # size reported by the content API (JuiceFS stat) may differ after the
    # quota cut a write short, so it is only required to exist.
    du_bytes = int(sh(sbx, f"du -B1 {q(mnt)}/fill.bin", user).stdout.split()[0])
    assert du_bytes >= GiB - FULL_TOLERANCE_GIB * GiB
    assert vol.get_info("fill.bin").size > 0
    sh(sbx, f"head -c 1048576 {q(mnt)}/fill.bin > /dev/null", user)

    # Resizing lifts the block; the new quota is applied asynchronously too.
    assert vol.resize(2).total_size_gib == 2
    info = _usage(vol, api)
    assert info.total_size_gib == 2
    assert info.used_size_gib is not None and info.available_size_gib is not None
    assert info.available_size_gib <= 1.0 + FULL_TOLERANCE_GIB
    assert abs(info.used_size_gib + info.available_size_gib - 2) < FULL_TOLERANCE_GIB
    _wait_sandbox_writable(sbx, settings, 16)
    vol.write_file("after-resize.bin", io.BufferedReader(PatternReader(PROBE_SIZE)))


@pytest.mark.slow
@pytest.mark.sandbox
def test_freeing_space_lifts_block(tracker, settings, api):
    user, mnt = settings.sandbox_user, settings.mount_path
    vol = tracker.create_volume("free-space")
    sbx = tracker.create_sandbox({mnt: vol})

    _fill(sbx, settings, f"{mnt}/fill.bin", OVER_1_GIB_MIB)
    _wait_usage_at_least(vol, api, settings, 1.0 - FULL_TOLERANCE_GIB)
    _wait_sandbox_blocked(sbx, settings)

    sh(sbx, f"rm -f {q(mnt)}/*.bin && sync", user)
    _wait_sandbox_writable(sbx, settings, 16)


@pytest.mark.slow
@pytest.mark.sandbox
def test_resized_limit_is_enforced(tracker, settings, api):
    mnt = settings.mount_path
    vol = tracker.create_volume("resized-limit", total_size_gib=2)
    sbx = tracker.create_sandbox({mnt: vol})

    _fill(sbx, settings, f"{mnt}/a.bin", 2 * 1024 + 100)
    _wait_usage_at_least(vol, api, settings, 2.0 - FULL_TOLERANCE_GIB)
    _wait_sandbox_blocked(sbx, settings)


@pytest.mark.slow
def test_api_upload_beyond_1_gib_is_blocked(tracker, settings, api):
    """Stream more than 1 GiB through the content API into an empty 1 GiB volume."""
    vol = tracker.create_volume("api-over-1g")
    vol.write_file("existing.txt", "keep me")

    # The first upload may be accepted (overcommit) or rejected part way.
    try:
        vol.write_file("huge.bin", io.BufferedReader(PatternReader(GiB + 128 * MiB)))
    except (NotEnoughSpaceException, VolumeException) as e:
        _assert_space_error(e)
    assert vol.read_file("existing.txt") == "keep me"

    if vol.exists("huge.bin"):
        _wait_usage_at_least(vol, api, settings, 1.0 - FULL_TOLERANCE_GIB)

        def rejected():
            try:
                vol.write_file(
                    f"more-{secrets.token_hex(3)}.bin",
                    io.BufferedReader(PatternReader(PROBE_SIZE)),
                )
            except (NotEnoughSpaceException, VolumeException) as e:
                _assert_space_error(e)
                return
            raise AssertionError("upload still accepted, quota not enforced yet")

        eventually(rejected, settings.quota_timeout, POLL_INTERVAL)


@pytest.mark.slow
def test_api_upload_after_resize_succeeds(tracker):
    vol = tracker.create_volume("api-resize", total_size_gib=1)
    vol.resize(2)
    size = GiB + 128 * MiB
    entry = vol.write_file("huge.bin", io.BufferedReader(PatternReader(size)))
    assert entry.size == size
