"""Volume content API: files, directories, metadata, ranges."""

import io
from concurrent.futures import ThreadPoolExecutor

import pytest

from ucloud_sandbox import (
    AuthenticationException,
    Volume,
    VolumeException,
    VolumeFileType,
    VolumePathNotFoundException,
)

from .support import MiB, PatternReader, assert_status, pattern_sha256, sha256_of


def test_write_and_read_text(shared_volume, workdir):
    path = f"{workdir}/hello.txt"
    entry = shared_volume.write_file(path, "hello volume\n")

    assert entry.type is VolumeFileType.FILE
    assert entry.size == len("hello volume\n")
    assert entry.path.lstrip("/") == path
    assert entry.name == "hello.txt"
    assert shared_volume.read_file(path) == "hello volume\n"


def test_unicode_and_binary_roundtrip(shared_volume, workdir):
    text = "你好，UCloud Sandbox 🚀\nñ é ü\n"
    shared_volume.write_file(f"{workdir}/u.txt", text)
    assert shared_volume.read_file(f"{workdir}/u.txt") == text

    data = bytes(range(256)) * 64
    shared_volume.write_file(f"{workdir}/b.bin", data)
    assert shared_volume.read_file(f"{workdir}/b.bin", format="bytes") == data


def test_unicode_file_name(shared_volume, workdir):
    path = f"{workdir}/目录 with space/文件 #1.txt"
    shared_volume.write_file(path, "x", force=True)
    assert shared_volume.exists(path)
    names = {e.name for e in shared_volume.list(f"{workdir}/目录 with space")}
    assert names == {"文件 #1.txt"}


def test_empty_file(shared_volume, workdir):
    entry = shared_volume.write_file(f"{workdir}/empty", b"")
    assert entry.size == 0
    assert shared_volume.read_file(f"{workdir}/empty", format="bytes") == b""


def test_stream_upload_and_download_checksum(shared_volume, workdir):
    size = MiB + 123  # not a multiple of the chunk size
    path = f"{workdir}/big.bin"

    reader = PatternReader(size, seed=7)
    entry = shared_volume.write_file(path, io.BufferedReader(reader))
    assert entry.size == size
    assert reader.bytes_read == size

    downloaded = shared_volume.read_file(path, format="stream")
    assert sha256_of(downloaded) == pattern_sha256(size, seed=7)


def test_default_ownership_and_mode(shared_volume, workdir):
    f = shared_volume.write_file(f"{workdir}/f", "x")
    assert (f.uid, f.gid) == (9090, 9090)
    assert f.mode & 0o777 == 0o666

    d = shared_volume.make_dir(f"{workdir}/d")
    assert d.type is VolumeFileType.DIRECTORY
    assert d.mode & 0o777 == 0o777


def test_write_with_explicit_metadata(shared_volume, workdir):
    entry = shared_volume.write_file(
        f"{workdir}/meta", "x", uid=1000, gid=1001, mode=0o640
    )
    assert (entry.uid, entry.gid, entry.mode & 0o777) == (1000, 1001, 0o640)


def test_write_without_force_conflicts_on_existing(shared_volume, workdir):
    path = f"{workdir}/once.txt"
    shared_volume.write_file(path, "first")

    with pytest.raises(VolumeException) as exc:
        shared_volume.write_file(path, "second")
    assert_status(exc.value, 409)
    assert shared_volume.read_file(path) == "first"

    shared_volume.write_file(path, "second", force=True)
    assert shared_volume.read_file(path) == "second"


def test_write_without_force_needs_parent(shared_volume, workdir):
    path = f"{workdir}/no/such/parent/f.txt"
    with pytest.raises(VolumePathNotFoundException):
        shared_volume.write_file(path, "x")
    assert not shared_volume.exists(f"{workdir}/no")

    shared_volume.write_file(path, "x", force=True)
    assert shared_volume.read_file(path) == "x"


def test_write_never_replaces_directory(shared_volume, workdir):
    shared_volume.make_dir(f"{workdir}/dir")
    with pytest.raises(VolumeException) as exc:
        shared_volume.write_file(f"{workdir}/dir", "x", force=True)
    assert_status(exc.value, 400, 409)
    assert shared_volume.get_info(f"{workdir}/dir").type is VolumeFileType.DIRECTORY


def test_make_dir(shared_volume, workdir):
    with pytest.raises(VolumePathNotFoundException):
        shared_volume.make_dir(f"{workdir}/a/b/c")

    entry = shared_volume.make_dir(f"{workdir}/a/b/c", create_parents=True, mode=0o755)
    assert entry.type is VolumeFileType.DIRECTORY
    assert entry.mode & 0o777 == 0o755
    assert shared_volume.get_info(f"{workdir}/a/b").type is VolumeFileType.DIRECTORY

    # force is the backward-compatible alias of create_parents
    shared_volume.make_dir(f"{workdir}/x/y", force=True)
    assert shared_volume.exists(f"{workdir}/x/y")


def test_make_dir_existing(shared_volume, workdir):
    shared_volume.make_dir(f"{workdir}/dup")
    with pytest.raises(VolumeException) as exc:
        shared_volume.make_dir(f"{workdir}/dup")
    assert_status(exc.value, 409)

    shared_volume.write_file(f"{workdir}/file", "x")
    with pytest.raises(VolumeException):
        shared_volume.make_dir(f"{workdir}/file", create_parents=True)


def test_list_depth_and_limit(shared_volume, workdir):
    for i in range(3):
        shared_volume.write_file(f"{workdir}/l1-{i}.txt", "x")
    shared_volume.write_file(f"{workdir}/sub/l2.txt", "x", force=True)
    shared_volume.write_file(f"{workdir}/sub/deeper/l3.txt", "x", force=True)

    top = {e.name: e for e in shared_volume.list(workdir)}
    assert set(top) == {"l1-0.txt", "l1-1.txt", "l1-2.txt", "sub"}
    assert top["sub"].type is VolumeFileType.DIRECTORY
    assert top["l1-0.txt"].size == 1

    deep = {e.path.lstrip("/") for e in shared_volume.list(workdir, depth=3)}
    assert f"{workdir}/sub/deeper/l3.txt" in deep
    assert f"{workdir}/sub/l2.txt" in deep

    assert len(shared_volume.list(workdir, limit=4)) == 4
    with pytest.raises(VolumeException) as exc:
        shared_volume.list(workdir, limit=2)
    assert_status(exc.value, 413)


@pytest.mark.parametrize(
    "bad", [{"depth": 0}, {"depth": 11}, {"limit": 0}, {"limit": 10001}]
)
def test_list_rejects_out_of_range_params(shared_volume, workdir, bad):
    with pytest.raises(VolumeException) as exc:
        shared_volume.list(workdir, **bad)
    assert_status(exc.value, 400)


def test_list_missing_and_file(shared_volume, workdir):
    with pytest.raises(VolumePathNotFoundException):
        shared_volume.list(f"{workdir}/missing")
    shared_volume.write_file(f"{workdir}/f", "x")
    with pytest.raises(VolumeException):
        shared_volume.list(f"{workdir}/f")


def test_root_listing_and_info(shared_volume, workdir):
    shared_volume.write_file(f"{workdir}/f", "x")
    assert "t" in {e.name for e in shared_volume.list()}
    assert "t" in {e.name for e in shared_volume.list("/")}
    assert shared_volume.get_info(".").type is VolumeFileType.DIRECTORY


def test_absolute_and_relative_paths_are_equivalent(shared_volume, workdir):
    shared_volume.write_file(f"/{workdir}/abs.txt", "abs")
    assert shared_volume.read_file(f"{workdir}/abs.txt") == "abs"
    assert shared_volume.read_file(f"./{workdir}/abs.txt") == "abs"


@pytest.mark.parametrize("path", ["../escape", "a/../../escape", "a\x00b"])
def test_path_traversal_rejected(shared_volume, path):
    with pytest.raises((VolumeException, VolumePathNotFoundException)) as exc:
        shared_volume.write_file(path, "x", force=True)
    if isinstance(exc.value, VolumeException):
        assert_status(exc.value, 400)


def test_get_info_and_exists(shared_volume, workdir):
    shared_volume.write_file(f"{workdir}/f.txt", "12345")
    info = shared_volume.get_info(f"{workdir}/f.txt")
    assert info.size == 5
    assert info.mtime is not None

    assert shared_volume.exists(f"{workdir}/f.txt") is True
    assert shared_volume.exists(workdir) is True
    assert shared_volume.exists(f"{workdir}/nope") is False
    with pytest.raises(VolumePathNotFoundException):
        shared_volume.get_info(f"{workdir}/nope")


def test_mtime_advances_on_overwrite(shared_volume, workdir):
    path = f"{workdir}/m.txt"
    before = shared_volume.write_file(path, "a").mtime
    after = shared_volume.write_file(path, "bb", force=True).mtime
    assert after >= before
    assert shared_volume.get_info(path).size == 2


def test_update_metadata(shared_volume, workdir):
    path = f"{workdir}/chmod.txt"
    shared_volume.write_file(path, "x")

    entry = shared_volume.update_metadata(path, mode=0o600)
    assert entry.mode & 0o777 == 0o600
    entry = shared_volume.update_metadata(path, uid=1234, gid=4321)
    assert (entry.uid, entry.gid) == (1234, 4321)
    assert entry.mode & 0o777 == 0o600

    info = shared_volume.get_info(path)
    assert (info.uid, info.gid, info.mode & 0o777) == (1234, 4321, 0o600)

    with pytest.raises(VolumePathNotFoundException):
        shared_volume.update_metadata(f"{workdir}/nope", mode=0o600)


def test_rename_file_and_directory(shared_volume, workdir):
    shared_volume.write_file(f"{workdir}/src.txt", "payload")
    moved = shared_volume.rename(f"{workdir}/src.txt", f"{workdir}/dst.txt")
    assert moved.name == "dst.txt"
    assert not shared_volume.exists(f"{workdir}/src.txt")
    assert shared_volume.read_file(f"{workdir}/dst.txt") == "payload"

    shared_volume.write_file(f"{workdir}/dir/inner.txt", "in", force=True)
    shared_volume.make_dir(f"{workdir}/target")
    shared_volume.rename(f"{workdir}/dir", f"{workdir}/target/dir2")
    assert shared_volume.read_file(f"{workdir}/target/dir2/inner.txt") == "in"


def test_rename_conflicts(shared_volume, workdir):
    shared_volume.write_file(f"{workdir}/a", "a")
    shared_volume.write_file(f"{workdir}/b", "b")

    with pytest.raises(VolumeException) as exc:
        shared_volume.rename(f"{workdir}/a", f"{workdir}/b")
    assert_status(exc.value, 409)
    assert shared_volume.read_file(f"{workdir}/b") == "b"

    with pytest.raises(VolumePathNotFoundException):
        shared_volume.rename(f"{workdir}/missing", f"{workdir}/c")
    with pytest.raises(VolumePathNotFoundException):
        shared_volume.rename(f"{workdir}/a", f"{workdir}/no-parent/c")
    assert shared_volume.read_file(f"{workdir}/a") == "a"


def test_remove(shared_volume, workdir):
    shared_volume.write_file(f"{workdir}/f", "x")
    shared_volume.remove(f"{workdir}/f")
    assert not shared_volume.exists(f"{workdir}/f")

    shared_volume.write_file(f"{workdir}/tree/a/b/c.txt", "x", force=True)
    shared_volume.write_file(f"{workdir}/tree/d.txt", "x", force=True)
    shared_volume.remove(f"{workdir}/tree")
    assert not shared_volume.exists(f"{workdir}/tree")

    with pytest.raises(VolumePathNotFoundException):
        shared_volume.remove(f"{workdir}/tree")


@pytest.mark.parametrize("root", [".", "/", ""])
def test_root_is_protected(shared_volume, root):
    with pytest.raises(VolumeException) as exc:
        shared_volume.remove(root)
    assert_status(exc.value, 400, 403, 409)
    with pytest.raises(VolumeException):
        shared_volume.rename(root, "renamed-root")
    assert shared_volume.get_info(".").type is VolumeFileType.DIRECTORY


def test_range_reads(shared_volume, workdir):
    data = bytes(range(256)) * 16  # 4096 bytes
    path = f"{workdir}/range.bin"
    shared_volume.write_file(path, data)

    def read(**kw):
        return shared_volume.read_file(path, format="bytes", **kw)

    assert read(offset=0, length=1024) == data[:1024]
    assert read(offset=1000, length=10) == data[1000:1010]
    assert read(offset=4000) == data[4000:]
    assert read(offset=4095, length=100) == data[4095:]
    assert read(offset=0, length=4096) == data
    assert (
        b"".join(shared_volume.read_file(path, format="stream", offset=10, length=5))
        == data[10:15]
    )
    assert shared_volume.read_file(path, format="text", offset=65, length=3) == "ABC"


def test_range_unsatisfiable(shared_volume, workdir):
    path = f"{workdir}/short.bin"
    shared_volume.write_file(path, b"0123456789")
    with pytest.raises(VolumeException) as exc:
        shared_volume.read_file(path, format="bytes", offset=100)
    assert_status(exc.value, 416)


def test_read_errors(shared_volume, workdir):
    with pytest.raises(VolumePathNotFoundException):
        shared_volume.read_file(f"{workdir}/nope")
    shared_volume.make_dir(f"{workdir}/d")
    with pytest.raises(VolumeException):
        shared_volume.read_file(f"{workdir}/d")


def test_concurrent_writes_to_distinct_files(shared_volume, workdir, settings):
    count = max(settings.perf_concurrency * 4, 16)

    def write(i: int):
        shared_volume.write_file(f"{workdir}/c-{i}.txt", f"content-{i}")

    with ThreadPoolExecutor(settings.perf_concurrency) as pool:
        list(pool.map(write, range(count)))

    names = {e.name for e in shared_volume.list(workdir)}
    assert names == {f"c-{i}.txt" for i in range(count)}
    for i in range(0, count, 5):
        assert shared_volume.read_file(f"{workdir}/c-{i}.txt") == f"content-{i}"


def test_concurrent_force_writes_to_same_file(shared_volume, workdir, settings):
    path = f"{workdir}/race.bin"
    payloads = [bytes([i]) * (256 * 1024) for i in range(settings.perf_concurrency)]

    with ThreadPoolExecutor(len(payloads)) as pool:
        list(
            pool.map(lambda p: shared_volume.write_file(path, p, force=True), payloads)
        )

    # The last writer wins; the file must never be a mix of two uploads.
    assert shared_volume.read_file(path, format="bytes") in payloads


def test_invalid_api_key_on_content_api(shared_volume, settings):
    vol = Volume(
        shared_volume.volume_id,
        shared_volume.name,
        **settings.api_params_with_key("invalid-e2e-key"),
    )
    with pytest.raises(AuthenticationException):
        vol.list()
    with pytest.raises(AuthenticationException):
        vol.write_file("unauthorized.txt", "x")
    assert not shared_volume.exists("unauthorized.txt")


def test_content_of_missing_volume(settings):
    vol = Volume(
        "00000000-0000-4000-8000-000000000000", "missing", **settings.api_params()
    )
    with pytest.raises((VolumePathNotFoundException, VolumeException)):
        vol.list()


@pytest.mark.asyncio
async def test_async_content(async_volume):
    vol = async_volume
    await vol.make_dir("a/b", create_parents=True)
    await vol.write_file("a/b/f.txt", "async")
    assert await vol.read_file("a/b/f.txt") == "async"
    assert (
        await vol.read_file("a/b/f.txt", format="bytes", offset=1, length=3) == b"syn"
    )

    stream = await vol.read_file("a/b/f.txt", format="stream", stream_idle_timeout=30)
    assert b"".join([c async for c in stream]) == b"async"

    big = MiB // 2 + 1
    await vol.write_file("big.bin", io.BufferedReader(PatternReader(big, seed=3)))
    stream = await vol.read_file("big.bin", format="stream")
    chunks = [c async for c in stream]
    assert sha256_of(chunks) == pattern_sha256(big, seed=3)

    assert (await vol.update_metadata("a/b/f.txt", mode=0o600)).mode & 0o777 == 0o600
    await vol.rename("a/b/f.txt", "a/g.txt")
    assert {e.name for e in await vol.list("a")} == {"b", "g.txt"}
    assert await vol.exists("a/b/f.txt") is False

    await vol.remove("a")
    assert await vol.exists("a") is False
    with pytest.raises(VolumePathNotFoundException):
        await vol.get_info("a")
