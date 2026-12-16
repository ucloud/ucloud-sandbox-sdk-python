import io
import json

import httpx
import pytest

from ucloud_sandbox import (
    AsyncVolume,
    AuthenticationException,
    InvalidArgumentException,
    NotEnoughSpaceException,
    UCloudSandbox,
    Volume,
    VolumeException,
    VolumeFileType,
    VolumeNotFoundException,
    VolumePathNotFoundException,
)
from ucloud_sandbox.api import client_async, client_sync
from ucloud_sandbox.volume.connection_config import VolumeConnectionConfig

DOMAIN = "private.example"
VOLUME_ID = "550e8400-e29b-41d4-a716-446655440000"

VOLUME_JSON = {
    "volumeID": VOLUME_ID,
    "name": "data",
    "totalSizeGiB": 2,
    "usedSizeGiB": 0.25,
    "availableSizeGiB": 1.75,
    "createdAt": "2026-11-25T08:00:00.123456789Z",
}

ENTRY_JSON = {
    "name": "a.txt",
    "type": "file",
    "path": "dir/a.txt",
    "size": 10,
    "mode": 420,
    "uid": 9090,
    "gid": 9090,
    "modifiedTime": "2026-11-25T08:00:00Z",
}

FILE_BODY = b"0123456789"


class Recorder:
    """httpx MockTransport handler that records requests."""

    def __init__(self, handler):
        self.handler = handler
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        return self.handler(request)

    async def handle_async(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        self.requests.append(request)
        return self.handler(request)


def default_handler(request: httpx.Request) -> httpx.Response:
    host, path, method = request.url.host, request.url.path, request.method
    if host == f"api.{DOMAIN}":
        if path == "/volumes" and method == "POST":
            return httpx.Response(201, json=VOLUME_JSON)
        if path == "/volumes" and method == "GET":
            return httpx.Response(
                200, json=[VOLUME_JSON, {"volumeID": "x", "name": "legacy"}]
            )
        if path == f"/volumes/{VOLUME_ID}" and method == "GET":
            return httpx.Response(200, json=VOLUME_JSON)
        if path == f"/volumes/{VOLUME_ID}/resize":
            body = json.loads(request.content)
            return httpx.Response(
                200, json={**VOLUME_JSON, "totalSizeGiB": body["totalSizeGiB"]}
            )
        return httpx.Response(404, json={"code": 404, "message": "volume not found"})

    assert host == f"volumecontent.{DOMAIN}"
    if path == f"/{VOLUME_ID}/directories" and method == "GET":
        return httpx.Response(200, json=[ENTRY_JSON])
    if path == f"/{VOLUME_ID}/files" and method == "GET":
        rng = request.headers.get("Range")
        if rng == "bytes=2-4":
            return httpx.Response(206, content=FILE_BODY[2:5])
        return httpx.Response(200, content=FILE_BODY)
    if path == f"/{VOLUME_ID}/files" and method == "PUT":
        return httpx.Response(200, json=ENTRY_JSON)
    if path == f"/{VOLUME_ID}/paths/rename":
        return httpx.Response(
            200, json={**ENTRY_JSON, "path": "b.txt", "name": "b.txt"}
        )
    if path == f"/{VOLUME_ID}/paths" and method == "DELETE":
        return httpx.Response(204)
    if path == f"/{VOLUME_ID}/paths":
        p = request.url.params.get("path")
        if p == "missing":
            return httpx.Response(404, json={"code": 404, "message": "path not found"})
        if p == "full":
            return httpx.Response(507, json={"code": 507, "message": "no space"})
        if p == "conflict":
            return httpx.Response(409, json={"code": 409, "message": "exists"})
        return httpx.Response(200, json=ENTRY_JSON)
    return httpx.Response(500, json={"code": 500, "message": "unexpected"})


@pytest.fixture
def recorder(monkeypatch):
    rec = Recorder(default_handler)
    sync_transport = httpx.MockTransport(rec)
    async_transport = httpx.MockTransport(rec.handle_async)
    monkeypatch.setattr(client_sync, "get_transport", lambda *a, **k: sync_transport)
    monkeypatch.setattr(
        client_sync, "get_httpx_transport", lambda *a, **k: sync_transport
    )
    monkeypatch.setattr(client_async, "get_transport", lambda *a, **k: async_transport)
    monkeypatch.setattr(
        client_async, "get_httpx_transport", lambda *a, **k: async_transport
    )
    monkeypatch.setenv("UCLOUD_SANDBOX_API_KEY", "env-key")
    monkeypatch.setenv("UCLOUD_SANDBOX_DOMAIN", DOMAIN)
    for var in (
        "UCLOUD_SANDBOX_REGION",
        "UCLOUD_SANDBOX_API_URL",
        "UCLOUD_SANDBOX_VOLUME_API_URL",
        "UCLOUD_SANDBOX_DEBUG",
        "UCLOUD_SANDBOX_INSECURE_HTTP",
    ):
        monkeypatch.delenv(var, raising=False)
    return rec


def make_volume() -> Volume:
    return Volume(VOLUME_ID, "data")


def test_content_config_uses_volumecontent_host(monkeypatch):
    monkeypatch.setenv("UCLOUD_SANDBOX_REGION", "cn-sh2")
    monkeypatch.delenv("UCLOUD_SANDBOX_VOLUME_API_URL", raising=False)
    monkeypatch.delenv("UCLOUD_SANDBOX_INSECURE_HTTP", raising=False)

    assert (
        VolumeConnectionConfig().api_url
        == "https://volumecontent.cn-sh2.sandbox.ucloudai.com"
    )
    assert (
        VolumeConnectionConfig(domain=DOMAIN, insecure_http=True).api_url
        == f"http://volumecontent.{DOMAIN}"
    )

    monkeypatch.setenv("UCLOUD_SANDBOX_VOLUME_API_URL", "http://127.0.0.1:9000")
    assert VolumeConnectionConfig().api_url == "http://127.0.0.1:9000"


def test_create_with_capacity(recorder):
    vol = Volume.create("data", total_size_gib=2)

    req = recorder.requests[-1]
    assert str(req.url) == f"https://api.{DOMAIN}/volumes"
    assert json.loads(req.content) == {"name": "data", "totalSizeGiB": 2}
    assert req.headers["X-API-Key"] == "env-key"
    assert vol.volume_id == VOLUME_ID
    assert vol.total_size_gib == 2
    assert vol.used_size_gib == 0.25
    assert vol.info.created_at is not None


def test_create_rejects_invalid_size(recorder):
    with pytest.raises(InvalidArgumentException):
        Volume.create("data", total_size_gib=0)
    assert recorder.requests == []


def test_list_and_get_info_class_forms(recorder):
    volumes = Volume.list()
    assert [v.name for v in volumes] == ["data", "legacy"]
    assert volumes[1].total_size_gib is None

    assert Volume.get_info(VOLUME_ID).available_size_gib == 1.75

    with pytest.raises(VolumeNotFoundException):
        Volume.get_info("unknown")
    assert Volume.destroy("unknown") is False


def test_resize_class_and_instance(recorder):
    assert Volume.resize(VOLUME_ID, 5).total_size_gib == 5

    vol = make_volume()
    info = vol.resize(8)
    assert info.total_size_gib == 8
    assert vol.total_size_gib == 8
    assert json.loads(recorder.requests[-1].content) == {"totalSizeGiB": 8}


def test_content_requests_use_api_key_and_content_host(recorder):
    entries = make_volume().list("dir", depth=2, limit=10)

    req = recorder.requests[-1]
    assert req.url.host == f"volumecontent.{DOMAIN}"
    assert req.url.path == f"/{VOLUME_ID}/directories"
    assert dict(req.url.params) == {"path": "dir", "depth": "2", "limit": "10"}
    assert req.headers["X-API-Key"] == "env-key"
    assert "Authorization" not in req.headers
    assert entries[0].type is VolumeFileType.FILE
    assert entries[0].atime is None and entries[0].ctime is None


def test_bound_client_params_reach_content_api(recorder):
    client = UCloudSandbox(api_key="bound-key", domain=DOMAIN)
    vol = client.Volume.connect(VOLUME_ID)
    vol.get_info("a.txt")

    assert [r.headers["X-API-Key"] for r in recorder.requests] == [
        "bound-key",
        "bound-key",
    ]


def test_make_dir_force_is_create_parents_alias(recorder):
    vol = make_volume()
    recorder.handler = lambda r: httpx.Response(
        200, json={**ENTRY_JSON, "type": "directory"}
    )

    entry = vol.make_dir("a/b", force=True, mode=0o755)
    assert json.loads(recorder.requests[-1].content) == {
        "path": "a/b",
        "createParents": True,
        "mode": 0o755,
    }
    assert entry.type is VolumeFileType.DIRECTORY


def test_read_file_ranges(recorder):
    vol = make_volume()

    assert vol.read_file("a.txt", format="bytes", offset=2, length=3) == b"234"
    assert recorder.requests[-1].headers["Range"] == "bytes=2-4"

    # A server that ignores Range sends the full body; the SDK slices it.
    assert vol.read_file("a.txt", offset=7) == "789"
    assert recorder.requests[-1].headers["Range"] == "bytes=7-"
    assert b"".join(vol.read_file("a.txt", format="stream", offset=7)) == b"789"

    assert vol.read_file("a.txt") == FILE_BODY.decode()
    assert "Range" not in recorder.requests[-1].headers


def test_write_file(recorder):
    vol = make_volume()

    vol.write_file("a.txt", io.BytesIO(b"hello"), force=True, mode=0o644)

    req = recorder.requests[-1]
    assert req.method == "PUT"
    assert dict(req.url.params) == {"path": "a.txt", "force": "true", "mode": "420"}
    assert req.content == b"hello"


def test_rename_remove_and_exists(recorder):
    vol = make_volume()

    assert vol.rename("a.txt", "b.txt").path == "b.txt"
    assert json.loads(recorder.requests[-1].content) == {
        "sourcePath": "a.txt",
        "destinationPath": "b.txt",
    }

    vol.remove("a.txt")
    assert recorder.requests[-1].method == "DELETE"

    assert vol.exists("a.txt") is True
    assert vol.exists("missing") is False


def test_error_mapping(recorder):
    vol = make_volume()

    with pytest.raises(VolumePathNotFoundException, match="path not found"):
        vol.get_info("missing")
    with pytest.raises(NotEnoughSpaceException):
        vol.get_info("full")
    with pytest.raises(VolumeException, match="409"):
        vol.get_info("conflict")
    with pytest.raises(InvalidArgumentException):
        vol.update_metadata("a.txt")


def test_missing_api_key(recorder, monkeypatch):
    monkeypatch.delenv("UCLOUD_SANDBOX_API_KEY")
    with pytest.raises(AuthenticationException):
        make_volume().list()
    assert recorder.requests == []


@pytest.mark.asyncio
async def test_async_volume(recorder):
    vol = await AsyncVolume.create("data", total_size_gib=2)
    assert vol.total_size_gib == 2

    assert (await vol.resize(3)).total_size_gib == 3
    assert (await vol.list())[0].name == "a.txt"
    assert await vol.read_file("a.txt", format="bytes", offset=2, length=3) == b"234"

    stream = await vol.read_file("a.txt", format="stream", offset=7)
    assert b"".join([chunk async for chunk in stream]) == b"789"

    stream = await vol.read_file("a.txt", format="stream", stream_idle_timeout=5)
    assert b"".join([chunk async for chunk in stream]) == FILE_BODY

    await vol.write_file("a.txt", io.BytesIO(b"hello"))
    assert recorder.requests[-1].content == b"hello"

    assert await vol.exists("missing") is False
    with pytest.raises(VolumePathNotFoundException):
        await vol.get_info("missing")
