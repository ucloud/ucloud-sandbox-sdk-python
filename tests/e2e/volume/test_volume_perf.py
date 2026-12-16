"""
Basic IO performance. Results are printed in the "volume IO performance"
section of the pytest summary and optionally written as JSON
(`--e2e-perf-report`). The tests only assert correctness, never speed.
"""

import io
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from .support import (
    release,
    KiB,
    MiB,
    PatternReader,
    latency_stats,
    pattern_sha256,
    q,
    sh,
    sha256_of,
    throughput_stats,
    timed_sh,
)

pytestmark = pytest.mark.perf


def _record_throughput(perf_record, scenario, size, seconds):
    stats = throughput_stats(size, seconds)
    detail = f"{size // MiB} MiB x {len(seconds)}, min {stats['min']:.1f}, max {stats['max']:.1f}"
    perf_record(scenario, "throughput", stats["mean"], "MiB/s", detail)


def _record_latency(perf_record, scenario, seconds, extra=""):
    stats = latency_stats(seconds)
    detail = f"n={len(seconds)} p95 {stats['p95']:.1f} p99 {stats['p99']:.1f} max {stats['max']:.1f}"
    perf_record(scenario, "latency p50", stats["p50"], "ms", f"{detail}{extra}")


@pytest.fixture(scope="module")
def perf_tracker(root_tracker, settings):
    t = root_tracker.child()
    yield t
    release(t, settings)


@pytest.fixture(scope="module")
def perf_volume(perf_tracker):
    return perf_tracker.create_volume("perf", total_size_gib=2)


def test_api_sequential_upload_and_download(perf_volume, settings, perf_record):
    size = settings.perf_size_mib * MiB
    up, down = [], []
    for i in range(settings.perf_rounds):
        path = f"seq/{i}.bin"
        start = time.perf_counter()
        perf_volume.write_file(
            path, io.BufferedReader(PatternReader(size, seed=i)), force=True
        )
        up.append(time.perf_counter() - start)

        start = time.perf_counter()
        digest = sha256_of(perf_volume.read_file(path, format="stream"))
        down.append(time.perf_counter() - start)
        assert digest == pattern_sha256(size, seed=i)

    _record_throughput(perf_record, "api upload (stream)", size, up)
    _record_throughput(perf_record, "api download (stream)", size, down)


def test_api_bytes_download(perf_volume, settings, perf_record):
    size = min(settings.perf_size_mib, 32) * MiB
    perf_volume.write_file(
        "bytes.bin", io.BufferedReader(PatternReader(size)), force=True
    )
    seconds = []
    for _ in range(settings.perf_rounds):
        start = time.perf_counter()
        data = perf_volume.read_file("bytes.bin", format="bytes")
        seconds.append(time.perf_counter() - start)
        assert len(data) == size
    _record_throughput(perf_record, "api download (bytes)", size, seconds)


def test_api_random_range_reads(perf_volume, settings, perf_record):
    size = settings.perf_size_mib * MiB
    perf_volume.write_file(
        "range.bin", io.BufferedReader(PatternReader(size, seed=5)), force=True
    )
    rng = random.Random(1)
    seconds = []
    for _ in range(max(settings.perf_small_files, 20)):
        offset = rng.randrange(0, size - 4 * KiB)
        start = time.perf_counter()
        data = perf_volume.read_file(
            "range.bin", format="bytes", offset=offset, length=4 * KiB
        )
        seconds.append(time.perf_counter() - start)
        assert len(data) == 4 * KiB
    _record_latency(perf_record, "api 4 KiB range read", seconds)


def test_api_small_files_sequential(perf_volume, settings, perf_record):
    n = settings.perf_small_files
    payload = b"x" * (4 * KiB)
    perf_volume.make_dir("small-seq", create_parents=True)

    writes, reads, stats = [], [], []
    for i in range(n):
        path = f"small-seq/{i}.txt"
        t0 = time.perf_counter()
        perf_volume.write_file(path, payload)
        t1 = time.perf_counter()
        perf_volume.get_info(path)
        t2 = time.perf_counter()
        perf_volume.read_file(path, format="bytes")
        t3 = time.perf_counter()
        writes.append(t1 - t0)
        stats.append(t2 - t1)
        reads.append(t3 - t2)

    _record_latency(perf_record, "api 4 KiB file write", writes)
    _record_latency(perf_record, "api get_info", stats)
    _record_latency(perf_record, "api 4 KiB file read", reads)
    perf_record("api 4 KiB file write", "ops", n / sum(writes), "ops/s", "sequential")

    start = time.perf_counter()
    entries = perf_volume.list("small-seq", limit=max(n, 1))
    _record_latency(
        perf_record,
        "api list",
        [time.perf_counter() - start],
        f", {len(entries)} entries",
    )
    assert len(entries) == n


def test_api_small_files_concurrent(perf_volume, settings, perf_record):
    n, workers = settings.perf_small_files, settings.perf_concurrency
    payload = b"y" * (4 * KiB)
    perf_volume.make_dir("small-par", create_parents=True)

    def write(i):
        start = time.perf_counter()
        perf_volume.write_file(f"small-par/{i}.txt", payload)
        return time.perf_counter() - start

    start = time.perf_counter()
    with ThreadPoolExecutor(workers) as pool:
        latencies = list(pool.map(write, range(n)))
    wall = time.perf_counter() - start

    perf_record("api 4 KiB file write", "ops", n / wall, "ops/s", f"{workers} workers")
    _record_latency(perf_record, f"api 4 KiB file write x{workers}", latencies)
    assert len(perf_volume.list("small-par", limit=max(n, 1))) == n


def test_api_parallel_upload(perf_volume, settings, perf_record):
    workers = settings.perf_concurrency
    size = max(settings.perf_size_mib // workers, 4) * MiB

    def upload(i):
        perf_volume.write_file(
            f"par/{i}.bin", io.BufferedReader(PatternReader(size, seed=i)), force=True
        )

    start = time.perf_counter()
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(upload, range(workers)))
    wall = time.perf_counter() - start
    perf_record(
        f"api upload x{workers}",
        "aggregate",
        size * workers / MiB / wall,
        "MiB/s",
        f"{workers} files of {size // MiB} MiB",
    )


@pytest.fixture(scope="module")
def sbx(perf_tracker, perf_volume, settings):
    return perf_tracker.create_sandbox({settings.mount_path: perf_volume})


@pytest.mark.sandbox
class TestSandboxIO:
    """IO measured inside a sandbox, on the volume and on local disk as a baseline."""

    @pytest.mark.parametrize("target", ["volume", "local"])
    def test_sequential_dd(self, sbx, settings, perf_record, target):
        user = settings.sandbox_user
        base = settings.mount_path if target == "volume" else "/tmp"
        path = f"{base}/dd-{target}.bin"
        mib = settings.perf_sandbox_size_mib
        write_s, read_s = [], []
        for _ in range(settings.perf_rounds):
            write_s.append(
                timed_sh(
                    sbx,
                    f"dd if=/dev/zero of={q(path)} bs=1M count={mib} conv=fsync status=none",
                    user,
                )
            )
            # Drop the page cache when allowed so reads hit the filesystem.
            sh(
                sbx,
                "sync; echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true",
                user,
                check=False,
            )
            read_s.append(
                timed_sh(sbx, f"dd if={q(path)} of=/dev/null bs=1M status=none", user)
            )
        sh(sbx, f"rm -f {q(path)}", user)
        _record_throughput(
            perf_record, f"sandbox dd write ({target})", mib * MiB, write_s
        )
        _record_throughput(
            perf_record, f"sandbox dd read ({target})", mib * MiB, read_s
        )

    @pytest.mark.parametrize("target", ["volume", "local"])
    def test_small_files(self, sbx, settings, perf_record, target):
        user, n = settings.sandbox_user, settings.perf_small_files
        base = f"{settings.mount_path if target == 'volume' else '/tmp'}/small-{target}"
        create = timed_sh(
            sbx,
            f"mkdir -p {q(base)} && for i in $(seq 1 {n}); do head -c 4096 /dev/zero > {q(base)}/f$i; done && sync",
            user,
        )
        stat = timed_sh(
            sbx, f"for i in $(seq 1 {n}); do stat {q(base)}/f$i > /dev/null; done", user
        )
        remove = timed_sh(sbx, f"rm -rf {q(base)} && sync", user)
        perf_record(
            f"sandbox 4 KiB create ({target})", "ops", n / create, "ops/s", f"n={n}"
        )
        perf_record(f"sandbox stat ({target})", "ops", n / stat, "ops/s", f"n={n}")
        perf_record(
            f"sandbox unlink ({target})", "ops", n / remove, "ops/s", f"n={n}, rm -rf"
        )

    def test_fio_random_io(self, sbx, settings, perf_record):
        user = settings.sandbox_user
        if sh(sbx, "command -v fio", user, check=False).exit_code != 0:
            pytest.skip("fio is not installed in the sandbox template")
        path = f"{settings.mount_path}/fio.bin"
        size = min(settings.perf_sandbox_size_mib, 256)
        for rw in ("randwrite", "randread"):
            out = sh(
                sbx,
                f"fio --name=e2e --filename={q(path)} --rw={rw} --bs=4k --size={size}M "
                f"--iodepth=16 --ioengine=libaio --direct=1 --runtime=10 --time_based "
                f"--group_reporting --output-format=json",
                user,
                timeout=120,
            ).stdout
            job = json.loads(out[out.index("{") :])["jobs"][0]
            side = job["write" if rw == "randwrite" else "read"]
            perf_record(
                f"sandbox fio 4k {rw} (volume)",
                "iops",
                side["iops"],
                "IOPS",
                f"{side['bw'] / 1024:.1f} MiB/s, clat p99 {side['clat_ns']['percentile'].get('99.000000', 0) / 1e6:.2f} ms",
            )
        sh(sbx, f"rm -f {q(path)}", user)
