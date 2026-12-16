"""Volume management API: create, inspect, list, resize, destroy."""

import pytest

from ucloud_sandbox import (
    AsyncVolume,
    AuthenticationException,
    InvalidArgumentException,
    UCloudSandbox,
    Volume,
    VolumeException,
    VolumeNotFoundException,
)

from .support import assert_status, eventually

MISSING_ID = "00000000-0000-4000-8000-000000000000"


def test_create_defaults_to_1_gib(tracker):
    vol = tracker.create_volume("default-size")

    assert vol.volume_id
    assert vol.name.startswith(tracker.settings.name_prefix)
    assert vol.total_size_gib == 1
    assert vol.used_size_gib is not None and vol.used_size_gib < 0.1
    assert vol.available_size_gib is not None and vol.available_size_gib > 0.9
    assert vol.info.created_at is not None


def test_create_with_explicit_size(tracker):
    vol = tracker.create_volume("explicit-size", total_size_gib=2)
    assert vol.total_size_gib == 2


def test_get_info_connect_and_list(tracker, api):
    vol = tracker.create_volume("inspect")

    info = Volume.get_info(vol.volume_id, **api)
    assert info.volume_id == vol.volume_id
    assert info.name == vol.name
    assert info.total_size_gib == 1

    connected = Volume.connect(vol.volume_id, **api)
    assert connected.name == vol.name
    assert connected.total_size_gib == 1

    listed = {v.volume_id: v for v in Volume.list(**api)}
    assert vol.volume_id in listed
    assert listed[vol.volume_id].name == vol.name


def test_duplicate_name_conflicts(tracker, api):
    vol = tracker.create_volume("dup")
    with pytest.raises(VolumeException) as exc:
        created = Volume.create(vol.name, **api)
        tracker.track_volume(created.volume_id)  # clean up if the server accepted it
    assert_status(exc.value, 409)


@pytest.mark.parametrize(
    "name",
    ["has space", "dot.name", "slash/name", "中文", "a" * 251],
    ids=["space", "dot", "slash", "unicode", "too-long"],
)
def test_invalid_name_rejected(tracker, api, name):
    with pytest.raises((VolumeException, InvalidArgumentException)) as exc:
        created = Volume.create(name, **api)
        tracker.track_volume(created.volume_id)
    if isinstance(exc.value, VolumeException):
        assert_status(exc.value, 400)


@pytest.mark.parametrize("size", [0, -1])
def test_invalid_size_rejected_client_side(api, size):
    with pytest.raises(InvalidArgumentException):
        Volume.create("never-created", total_size_gib=size, **api)


def test_resize_grows_capacity(tracker, api):
    vol = tracker.create_volume("resize")

    info = vol.resize(2)
    assert info.total_size_gib == 2
    assert vol.total_size_gib == 2

    assert Volume.resize(vol.volume_id, 3, **api).total_size_gib == 3
    assert Volume.get_info(vol.volume_id, **api).total_size_gib == 3


@pytest.mark.parametrize("new_size", [1, 2], ids=["same", "smaller"])
def test_resize_must_grow(tracker, new_size):
    vol = tracker.create_volume("shrink", total_size_gib=2)
    with pytest.raises(VolumeException) as exc:
        vol.resize(new_size)
    assert_status(exc.value, 400)
    assert vol.total_size_gib == 2


def test_resize_beyond_project_limit(tracker):
    vol = tracker.create_volume("huge")
    with pytest.raises(Exception) as exc:
        vol.resize(1_000_000)
    assert_status(exc.value, 400, 409, 507)


def test_destroy(tracker, api):
    vol = tracker.create_volume("destroy")

    assert tracker.destroy_volume(vol.volume_id) is True
    assert Volume.destroy(vol.volume_id, **api) is False

    with pytest.raises(VolumeNotFoundException):
        Volume.get_info(vol.volume_id, **api)
    eventually(lambda: _assert_not_listed(vol.volume_id, api), timeout=30)


def _assert_not_listed(volume_id, api):
    assert volume_id not in {v.volume_id for v in Volume.list(**api)}


def test_missing_volume(api):
    assert Volume.destroy(MISSING_ID, **api) is False
    with pytest.raises(VolumeNotFoundException):
        Volume.get_info(MISSING_ID, **api)
    with pytest.raises(VolumeNotFoundException):
        Volume.connect(MISSING_ID, **api)
    with pytest.raises(VolumeNotFoundException):
        Volume.resize(MISSING_ID, 2, **api)


def test_invalid_api_key_rejected(settings):
    params = settings.api_params_with_key("invalid-e2e-key")
    with pytest.raises(AuthenticationException):
        Volume.list(**params)
    with pytest.raises(AuthenticationException):
        Volume.create("never-created", **params)


def test_bound_client(tracker, settings):
    client = UCloudSandbox(**settings.api_params())
    vol = client.Volume.create(tracker.volume_name("bound"))
    tracker.track_volume(vol.volume_id)

    vol.write_file("hello.txt", "bound")
    again = client.Volume.connect(vol.volume_id)
    assert again.read_file("hello.txt") == "bound"
    assert vol.volume_id in {v.volume_id for v in client.Volume.list()}


@pytest.mark.asyncio
async def test_async_lifecycle(tracker, settings):
    api = settings.api_params()
    vol = await AsyncVolume.create(tracker.volume_name("async"), **api)
    tracker.track_volume(vol.volume_id)
    assert vol.total_size_gib == 1

    info = await AsyncVolume.get_info(vol.volume_id, **api)
    assert info.name == vol.name
    assert vol.volume_id in {v.volume_id for v in await AsyncVolume.list(**api)}

    assert (await vol.resize(2)).total_size_gib == 2

    connected = await AsyncVolume.connect(vol.volume_id, **api)
    assert connected.total_size_gib == 2

    assert await AsyncVolume.destroy(vol.volume_id, **api) is True
    assert await AsyncVolume.destroy(vol.volume_id, **api) is False
    tracker.untrack_volume(vol.volume_id)
