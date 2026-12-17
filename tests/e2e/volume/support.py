"""
Volume-specific test data and perf helpers, plus re-exports of the shared e2e
support so existing volume tests keep importing from `.support`.
"""

import hashlib
import io
import random
import statistics
from typing import Iterable, Iterator, List

from tests.e2e.support import (
    GiB,
    KiB,
    MiB,
    OPTIONS,
    PERF_RESULTS,
    FLAGS,
    E2ESettings,
    ResourceTracker,
    ShellResult,
    assert_status,
    eventually,
    get_flag,
    get_option,
    load_settings,
    q,
    release,
    sh,
    unique,
)

__all__ = [
    "E2ESettings",
    "FLAGS",
    "GiB",
    "KiB",
    "MiB",
    "OPTIONS",
    "PERF_RESULTS",
    "PatternReader",
    "ResourceTracker",
    "ShellResult",
    "assert_status",
    "eventually",
    "get_flag",
    "get_option",
    "latency_stats",
    "load_settings",
    "pattern_chunks",
    "pattern_sha256",
    "percentile",
    "q",
    "release",
    "sh",
    "sha256_of",
    "throughput_stats",
    "timed_sh",
    "unique",
]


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


def timed_sh(sbx, cmd: str, user: str, timeout: float = 600) -> float:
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


def throughput_stats(size_bytes: int, seconds: List[float]) -> dict:
    rates = [size_bytes / MiB / s for s in seconds if s > 0]
    return {
        "mean": statistics.mean(rates),
        "min": min(rates),
        "max": max(rates),
    }


def latency_stats(seconds: List[float]) -> dict:
    ms = [s * 1000 for s in seconds]
    return {
        "p50": percentile(ms, 50),
        "p95": percentile(ms, 95),
        "p99": percentile(ms, 99),
        "max": max(ms),
    }
