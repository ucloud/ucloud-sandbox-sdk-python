"""Filesystem API inside a sandbox: read/write, list, info, rename, remove."""

import io

import pytest

from ucloud_sandbox import FileNotFoundException, FileType
from ucloud_sandbox.sandbox.filesystem.filesystem import WriteEntry

from ..support import unique

pytestmark = pytest.mark.sandbox


@pytest.fixture
def base(sandbox, settings):
    path = f"/tmp/{unique('files')}"
    sandbox.files.make_dir(path, user=settings.sandbox_user)
    return path


def test_write_and_read_text_and_bytes(sandbox, settings, base):
    text = "你好，UCloud Sandbox\nline 2\n"
    info = sandbox.files.write(
        f"{base}/text.txt", text, user=settings.sandbox_user
    )
    assert info.path == f"{base}/text.txt"
    assert info.name == "text.txt"
    assert info.type is FileType.FILE
    assert sandbox.files.read(f"{base}/text.txt", user=settings.sandbox_user) == text

    data = bytes(range(256)) * 16
    sandbox.files.write(f"{base}/data.bin", data, user=settings.sandbox_user)
    assert sandbox.files.read(
        f"{base}/data.bin", format="bytes", user=settings.sandbox_user
    ) == data

    sandbox.files.write(f"{base}/empty", b"", user=settings.sandbox_user)
    assert sandbox.files.read(
        f"{base}/empty", format="bytes", user=settings.sandbox_user
    ) == b""


def test_write_creates_parents_and_overwrites(sandbox, settings, base):
    path = f"{base}/nested/deeper/file.txt"
    sandbox.files.write(path, "first", user=settings.sandbox_user)
    assert sandbox.files.read(path, user=settings.sandbox_user) == "first"

    sandbox.files.write(path, "second", user=settings.sandbox_user)
    assert sandbox.files.read(path, user=settings.sandbox_user) == "second"


def test_write_multiple_files_and_stream_upload(sandbox, settings, base):
    entries = [
        WriteEntry(path=f"{base}/multi/a.txt", data="a"),
        WriteEntry(path=f"{base}/multi/b.txt", data=b"b"),
    ]
    infos = sandbox.files.write_files(entries, user=settings.sandbox_user)
    assert [i.name for i in infos] == ["a.txt", "b.txt"]
    assert sandbox.files.read(f"{base}/multi/a.txt", user=settings.sandbox_user) == "a"

    payload = b"x" * (256 * 1024)
    sandbox.files.write(
        f"{base}/stream.bin",
        io.BytesIO(payload),
        user=settings.sandbox_user,
    )
    assert sandbox.files.read(
        f"{base}/stream.bin", format="bytes", user=settings.sandbox_user
    ) == payload


def test_stream_read_and_gzip(sandbox, settings, base):
    content = "streamed content\n" * 10_000
    path = f"{base}/large.txt"
    sandbox.files.write(path, content, user=settings.sandbox_user)

    stream = sandbox.files.read(path, format="stream", user=settings.sandbox_user)
    assert b"".join(stream).decode() == content

    with sandbox.files.read(
        path, format="stream", gzip=True, user=settings.sandbox_user
    ) as gz_stream:
        assert b"".join(gz_stream).decode() == content


def test_list_exists_and_get_info(sandbox, settings, base):
    sandbox.files.make_dir(f"{base}/dir/sub", user=settings.sandbox_user)
    sandbox.files.write(f"{base}/file.txt", "content", user=settings.sandbox_user)

    shallow = {
        e.name: e for e in sandbox.files.list(base, depth=1, user=settings.sandbox_user)
    }
    assert set(shallow) == {"dir", "file.txt"}
    assert shallow["dir"].type is FileType.DIR
    assert shallow["file.txt"].type is FileType.FILE

    deep = {
        e.name: e for e in sandbox.files.list(base, depth=2, user=settings.sandbox_user)
    }
    assert {"dir", "sub", "file.txt"} <= set(deep)

    assert sandbox.files.exists(f"{base}/file.txt", user=settings.sandbox_user)
    assert not sandbox.files.exists(f"{base}/missing", user=settings.sandbox_user)

    info = sandbox.files.get_info(f"{base}/file.txt", user=settings.sandbox_user)
    assert info.name == "file.txt"
    assert info.path == f"{base}/file.txt"
    assert info.type is FileType.FILE
    assert info.size == len("content")
    assert info.mode & 0o777 == 0o644
    assert info.modified_time is not None


def test_make_dir_rename_and_remove(sandbox, settings, base):
    new_dir = f"{base}/made/nested"
    assert sandbox.files.make_dir(new_dir, user=settings.sandbox_user) is True
    assert sandbox.files.make_dir(new_dir, user=settings.sandbox_user) is False
    assert sandbox.files.exists(new_dir, user=settings.sandbox_user)

    old_path = f"{base}/old.txt"
    new_path = f"{base}/renamed.txt"
    sandbox.files.write(old_path, "payload", user=settings.sandbox_user)
    renamed = sandbox.files.rename(old_path, new_path, user=settings.sandbox_user)
    assert renamed.path == new_path
    assert not sandbox.files.exists(old_path, user=settings.sandbox_user)
    assert sandbox.files.read(new_path, user=settings.sandbox_user) == "payload"

    sandbox.files.remove(new_path, user=settings.sandbox_user)
    assert not sandbox.files.exists(new_path, user=settings.sandbox_user)

    sandbox.files.remove(f"{base}/made", user=settings.sandbox_user)
    assert not sandbox.files.exists(f"{base}/made", user=settings.sandbox_user)


def test_missing_paths_raise(sandbox, settings, base):
    missing = f"{base}/does-not-exist"
    with pytest.raises(FileNotFoundException):
        sandbox.files.read(missing, user=settings.sandbox_user)
    with pytest.raises(FileNotFoundException):
        sandbox.files.get_info(missing, user=settings.sandbox_user)
    with pytest.raises(FileNotFoundException):
        sandbox.files.rename(missing, f"{base}/new", user=settings.sandbox_user)
