"""
Settings, resource tracking and helpers for the volume e2e suite.
"""

import hashlib
import io
import os
import random
import re
import secrets
import shlex
import statistics
import time
import warnings
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

import pytest

from ucloud_sandbox import (
    CommandExitException,
    RateLimitException,
    Sandbox,
    Volume,
    VolumeException,
    get_ucloud_sandbox_domain,
)

KiB = 1024
MiB = 1024 * KiB
GiB = 1024 * MiB

VOLUME_CREATE_RETRY_SECONDS = 120

PERF_RESULTS = pytest.StashKey[List[Dict[str, Any]]]()
"""Rows printed in the terminal summary and written to --e2e-perf-report."""

# (option, env var, default, help)
OPTIONS: List[Tuple[str, str, Optional[str], str]] = [
    (
        "--e2e-template",
        "UCLOUD_SANDBOX_E2E_TEMPLATE",
        None,
        "Sandbox template for mount tests, defaults to the SDK default",
    ),
    (
        "--e2e-sandbox-user",
        "UCLOUD_SANDBOX_E2E_SANDBOX_USER",
        "root",
        "User that runs commands inside the sandbox",
    ),
    (
        "--e2e-mount-path",
        "UCLOUD_SANDBOX_E2E_MOUNT_PATH",
        "/mnt/data",
        "Mount path of the test volume inside the sandbox",
    ),
    (
        "--e2e-name-prefix",
        "UCLOUD_SANDBOX_E2E_NAME_PREFIX",
        "sdk-e2e",
        "Prefix of volumes created by the suite",
    ),
    (
        "--e2e-max-volumes",
        "UCLOUD_SANDBOX_E2E_MAX_VOLUMES",
        "5",
        "Volume count limit of the project; the suite never holds more",
    ),
    (
        "--e2e-quota-timeout",
        "UCLOUD_SANDBOX_E2E_QUOTA_TIMEOUT",
        "180",
        "Seconds to wait for asynchronous usage stats and quota enforcement",
    ),
    (
        "--e2e-perf-size-mib",
        "UCLOUD_SANDBOX_E2E_PERF_SIZE_MIB",
        "4",
        "File size used by API throughput tests, in MiB (limited by your bandwidth)",
    ),
    (
        "--e2e-perf-sandbox-size-mib",
        "UCLOUD_SANDBOX_E2E_PERF_SANDBOX_SIZE_MIB",
        "128",
        "File size used by in-sandbox dd/fio tests, in MiB (in-region, not limited by your bandwidth)",
    ),
    (
        "--e2e-perf-rounds",
        "UCLOUD_SANDBOX_E2E_PERF_ROUNDS",
        "2",
        "Repetitions of each throughput measurement",
    ),
    (
        "--e2e-perf-small-files",
        "UCLOUD_SANDBOX_E2E_PERF_SMALL_FILES",
        "20",
        "Number of files used by small-file tests",
    ),
    (
        "--e2e-perf-concurrency",
        "UCLOUD_SANDBOX_E2E_PERF_CONCURRENCY",
        "8",
        "Worker count for concurrent tests",
    ),
    (
        "--e2e-perf-report",
        "UCLOUD_SANDBOX_E2E_PERF_REPORT",
        None,
        "Write perf results to this JSON file",
    ),
]

# (flag, env var, help)
FLAGS: List[Tuple[str, str, str]] = [
    (
        "--e2e",
        "UCLOUD_SANDBOX_E2E",
        "Run e2e tests even when tests/e2e is not selected explicitly",
    ),
    (
        "--e2e-slow",
        "UCLOUD_SANDBOX_E2E_SLOW",
        "Also run tests that upload more than 1 GiB through the API",
    ),
    (
        "--e2e-keep",
        "UCLOUD_SANDBOX_E2E_KEEP",
        "Keep volumes and sandboxes after the run (debugging)",
    ),
    (
        "--e2e-cleanup-stale",
        "UCLOUD_SANDBOX_E2E_CLEANUP_STALE",
        "Before the run, delete leftover volumes whose name starts with the prefix",
    ),
]

_ENV_BY_OPTION = {
    **{name: env for name, env, _, _ in OPTIONS},
    **{name: env for name, env, _ in FLAGS},
}
_DEFAULT_BY_OPTION = {name: default for name, _, default, _ in OPTIONS}


def get_option(config: pytest.Config, name: str) -> Optional[str]:
    """CLI value, then env var, then default. Env is read lazily so `.env` applies."""
    value = config.getoption(name)
    if value is None:
        value = os.getenv(_ENV_BY_OPTION[name]) or _DEFAULT_BY_OPTION[name]
    return value


def get_flag(config: pytest.Config, name: str) -> bool:
    if config.getoption(name):
        return True
    return os.getenv(_ENV_BY_OPTION[name], "").lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class E2ESettings:
    api_key: str
    """Only used to decide whether e2e runs; the SDK reads its own env vars."""
    template: Optional[str]
    sandbox_user: str
    mount_path: str
    name_prefix: str
    quota_timeout: int
    max_volumes: int
    perf_size_mib: int
    perf_sandbox_size_mib: int
    perf_rounds: int
    perf_small_files: int
    perf_concurrency: int
    slow: bool
    keep: bool
    cleanup_stale: bool

    def api_params(self) -> Dict[str, Any]:
        """Connection params for SDK calls.

        Empty on purpose: the API key, region, domain and URLs come from the
        SDK's own `UCLOUD_SANDBOX_*` environment variables.
        """
        return {}

    def api_params_with_key(self, api_key: str) -> Dict[str, Any]:
        return {**self.api_params(), "api_key": api_key}

    @property
    def effective_domain(self) -> str:
        return get_ucloud_sandbox_domain()


def _e2e_selected(config: pytest.Config) -> bool:
    """Whether the command line points at tests/e2e (or something inside it)."""
    for arg in config.args:
        parts = os.path.normpath(arg.split("::")[0]).split(os.sep)
        if "e2e" in parts:
            return True
    return False


def load_settings(config: pytest.Config) -> Optional[E2ESettings]:
    """Return the settings, or `None` when e2e tests are not enabled."""
    api_key = os.getenv("UCLOUD_SANDBOX_API_KEY")
    if not api_key:
        return None
    if not (get_flag(config, "--e2e") or _e2e_selected(config)):
        return None
    prefix = get_option(config, "--e2e-name-prefix") or "sdk-e2e"
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", prefix):
        raise pytest.UsageError(f"invalid --e2e-name-prefix: {prefix!r}")

    def as_int(name: str) -> int:
        value = get_option(config, name)
        try:
            return int(value or "")
        except ValueError:
            raise pytest.UsageError(f"{name} must be an integer, got {value!r}")

    return E2ESettings(
        api_key=api_key,
        template=get_option(config, "--e2e-template"),
        sandbox_user=get_option(config, "--e2e-sandbox-user") or "root",
        mount_path=(get_option(config, "--e2e-mount-path") or "/mnt/data").rstrip("/"),
        name_prefix=prefix,
        quota_timeout=as_int("--e2e-quota-timeout"),
        max_volumes=as_int("--e2e-max-volumes"),
        perf_size_mib=as_int("--e2e-perf-size-mib"),
        perf_sandbox_size_mib=as_int("--e2e-perf-sandbox-size-mib"),
        perf_rounds=as_int("--e2e-perf-rounds"),
        perf_small_files=as_int("--e2e-perf-small-files"),
        perf_concurrency=as_int("--e2e-perf-concurrency"),
        slow=get_flag(config, "--e2e-slow"),
        keep=get_flag(config, "--e2e-keep"),
        cleanup_stale=get_flag(config, "--e2e-cleanup-stale"),
    )


class ResourceTracker:
    """Creates volumes and sandboxes and always cleans them up.

    Sandboxes are killed before volumes are destroyed, because the server
    refuses to delete a volume that a running or paused sandbox mounts.

    The project allows only a few volumes (`--e2e-max-volumes`), so every test
    gets a child tracker that is cleaned up when the test ends; the root
    tracker counts the volumes alive across all children.
    """

    def __init__(
        self, settings: E2ESettings, parent: Optional["ResourceTracker"] = None
    ):
        self.settings = settings
        self.root: ResourceTracker = parent.root if parent else self
        self.run_id = (
            parent.run_id
            if parent
            else time.strftime("%m%d%H%M%S") + secrets.token_hex(2)
        )
        self.volume_ids: List[str] = []
        self.sandboxes: List[Sandbox] = []
        self._counter = 0
        self._live: set = set()  # only used on the root

    def child(self) -> "ResourceTracker":
        return ResourceTracker(self.settings, parent=self)

    def volume_name(self, label: str) -> str:
        self.root._counter += 1
        label = re.sub(r"[^a-zA-Z0-9_-]", "-", label)[:40]
        return f"{self.settings.name_prefix}-{self.run_id}-{self.root._counter}-{label}"

    def track_volume(self, volume_id: str) -> None:
        if volume_id not in self.volume_ids:
            self.volume_ids.append(volume_id)
        self.root._live.add(volume_id)

    def untrack_volume(self, volume_id: str) -> None:
        if volume_id in self.volume_ids:
            self.volume_ids.remove(volume_id)
        self.root._live.discard(volume_id)

    def check_volume_quota(self) -> None:
        limit = self.settings.max_volumes
        if len(self.root._live) >= limit:
            raise RuntimeError(
                f"e2e already holds {len(self.root._live)} volumes, the limit is "
                f"{limit} (--e2e-max-volumes); a test leaks volumes or runs too "
                "many in parallel"
            )

    def create_volume(self, label: str, total_size_gib: Optional[int] = None) -> Volume:
        self.check_volume_quota()
        name = self.volume_name(label)
        deadline = time.monotonic() + VOLUME_CREATE_RETRY_SECONDS
        while True:
            try:
                vol = Volume.create(
                    name, total_size_gib=total_size_gib, **self.settings.api_params()
                )
                break
            except RateLimitException:
                # The server answers 429 "insufficient available volumes,
                # please retry later" right after volumes are deleted.
                if time.monotonic() > deadline:
                    raise
                time.sleep(5)
        self.track_volume(vol.volume_id)
        return vol

    def create_sandbox(
        self, volume_mounts: Dict[str, Any], timeout: int = 900
    ) -> Sandbox:
        kwargs: Dict[str, Any] = dict(self.settings.api_params())
        if self.settings.template:
            kwargs["template"] = self.settings.template
        sbx = Sandbox.create(timeout=timeout, volume_mounts=volume_mounts, **kwargs)
        self.sandboxes.append(sbx)
        return sbx

    def kill_sandbox(self, sbx: Sandbox) -> None:
        try:
            sbx.kill()
        finally:
            if sbx in self.sandboxes:
                self.sandboxes.remove(sbx)

    def destroy_volume(self, volume_id: str, wait: float = 120) -> bool:
        """Destroy a volume, retrying while a just-killed sandbox still holds it."""
        deadline = time.monotonic() + wait
        while True:
            try:
                result = Volume.destroy(volume_id, **self.settings.api_params())
                break
            except VolumeException as e:
                if not str(e).startswith("409") or time.monotonic() > deadline:
                    raise
                time.sleep(3)
        self.untrack_volume(volume_id)
        return result

    def cleanup(self) -> List[str]:
        errors: List[str] = []
        for sbx in list(self.sandboxes):
            try:
                self.kill_sandbox(sbx)
            except Exception as e:  # noqa: BLE001 - report every leftover
                errors.append(f"kill sandbox {sbx.sandbox_id}: {e!r}")
        for volume_id in list(self.volume_ids):
            try:
                self.destroy_volume(volume_id)
            except Exception as e:  # noqa: BLE001
                errors.append(f"destroy volume {volume_id}: {e!r}")
        return errors

    def count_project_volumes(self) -> int:
        return len(Volume.list(**self.settings.api_params()))

    def cleanup_stale(self) -> List[str]:
        """Destroy leftover volumes from earlier runs (same name prefix)."""
        removed = []
        prefix = f"{self.settings.name_prefix}-"
        for info in Volume.list(**self.settings.api_params()):
            if info.name.startswith(prefix):
                try:
                    Volume.destroy(info.volume_id, **self.settings.api_params())
                    removed.append(info.name)
                except VolumeException:
                    pass  # still mounted somewhere; leave it
        return removed


def release(t: "ResourceTracker", settings: E2ESettings) -> None:
    """Clean up a tracker unless --e2e-keep is set."""
    if settings.keep:
        if t.volume_ids or t.sandboxes:
            print(
                f"\n--e2e-keep: left volumes {t.volume_ids} "
                f"and sandboxes {[s.sandbox_id for s in t.sandboxes]}"
            )
        return
    errors = t.cleanup()
    if errors:
        warnings.warn("e2e cleanup failed:\n" + "\n".join(errors))


def unique(label: str = "t") -> str:
    return f"{label}-{secrets.token_hex(4)}"


def eventually(
    check: Callable[[], Any], timeout: float = 30, interval: float = 1
) -> Any:
    """Retry `check` until it stops raising AssertionError or the timeout passes."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return check()
        except AssertionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(interval)


def assert_status(exc: BaseException, *codes: int) -> None:
    """Assert an SDK exception message starts with one of the HTTP status codes."""
    text = str(exc)
    assert any(text.startswith(f"{c}:") for c in codes), (
        f"expected status {codes}, got {type(exc).__name__}: {text}"
    )


# --- deterministic test data -------------------------------------------------

_BLOCK = MiB


def pattern_chunks(size: int, seed: int = 0) -> Iterator[bytes]:
    """Yield `size` pseudo-random bytes without holding them in memory.

    Each MiB differs (its index is mixed into the first 8 bytes), so a
    misplaced or repeated block changes the checksum.
    """
    base = random.Random(seed).randbytes(_BLOCK)
    index = 0
    remaining = size
    while remaining > 0:
        block = index.to_bytes(8, "little") + base[8:]
        chunk = block[: min(_BLOCK, remaining)]
        yield chunk
        remaining -= len(chunk)
        index += 1


def pattern_sha256(size: int, seed: int = 0) -> str:
    return sha256_of(pattern_chunks(size, seed))


def sha256_of(chunks: Iterable[bytes]) -> str:
    h = hashlib.sha256()
    for chunk in chunks:
        h.update(chunk)
    return h.hexdigest()


class PatternReader(io.RawIOBase):
    """File-like object streaming `pattern_chunks`; counts the bytes read."""

    def __init__(self, size: int, seed: int = 0):
        self._chunks = pattern_chunks(size, seed)
        self._buf = b""
        self.bytes_read = 0

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while not self._buf:
            try:
                self._buf = next(self._chunks)
            except StopIteration:
                return 0
        n = min(len(b), len(self._buf))
        b[:n] = self._buf[:n]
        self._buf = self._buf[n:]
        self.bytes_read += n
        return n


# --- sandbox helpers ---------------------------------------------------------


@dataclass
class ShellResult:
    exit_code: int
    stdout: str
    stderr: str


def sh(
    sbx: Sandbox, cmd: str, user: str, timeout: float = 120, check: bool = True
) -> ShellResult:
    """Run a shell command in the sandbox. With `check=False`, a non-zero exit is returned."""
    try:
        r = sbx.commands.run(cmd, user=user, timeout=timeout)
        return ShellResult(r.exit_code, r.stdout, r.stderr)
    except CommandExitException as e:
        if check:
            raise AssertionError(
                f"command failed ({e.exit_code}): {cmd}\nstdout: {e.stdout}\nstderr: {e.stderr}"
            ) from e
        return ShellResult(e.exit_code, e.stdout, e.stderr)


def q(path: str) -> str:
    return shlex.quote(path)


def timed_sh(sbx: Sandbox, cmd: str, user: str, timeout: float = 600) -> float:
    """Run `cmd` in the sandbox and return its wall time in seconds, measured in the sandbox."""
    script = f"s=$(date +%s%N); {cmd}; rc=$?; e=$(date +%s%N); echo $((e-s)); exit $rc"
    out = sh(sbx, f"sh -c {q(script)}", user=user, timeout=timeout).stdout
    return int(out.strip().splitlines()[-1]) / 1e9


# --- perf helpers ------------------------------------------------------------


def percentile(values: List[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    k = (len(ordered) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def throughput_stats(size_bytes: int, seconds: List[float]) -> Dict[str, float]:
    rates = [size_bytes / MiB / s for s in seconds if s > 0]
    return {
        "mean": statistics.mean(rates),
        "min": min(rates),
        "max": max(rates),
    }


def latency_stats(seconds: List[float]) -> Dict[str, float]:
    ms = [s * 1000 for s in seconds]
    return {
        "p50": percentile(ms, 50),
        "p95": percentile(ms, 95),
        "p99": percentile(ms, 99),
        "max": max(ms),
    }
