"""Volumes mounted into sandboxes: data flow, multi-mount visibility, persistence."""

import io

import pytest

from ucloud_sandbox import Volume, VolumeException, VolumeFileType

from .support import (
    MiB,
    PatternReader,
    assert_status,
    eventually,
    pattern_sha256,
    q,
    sh,
    sha256_of,
)

pytestmark = pytest.mark.sandbox

# Mounted filesystems may cache attributes for a short while, so cross-client
# visibility is checked with a retry window instead of immediately.
VISIBILITY_TIMEOUT = 60


@pytest.fixture
def mounted(tracker, volume, settings):
    """A fresh volume mounted into one sandbox: (volume, sandbox, mount_path)."""
    sbx = tracker.create_sandbox({settings.mount_path: volume})
    return volume, sbx, settings.mount_path


def test_sandbox_sees_mount(mounted, settings):
    _, sbx, mnt = mounted
    out = sh(sbx, f"mount | grep -F {q(mnt)} || df -h {q(mnt)}", settings.sandbox_user)
    assert mnt in out.stdout
    sh(sbx, f"test -d {q(mnt)} && test -w {q(mnt)}", settings.sandbox_user)


def test_sandbox_write_visible_via_api(mounted, settings):
    vol, sbx, mnt = mounted
    user = settings.sandbox_user
    sh(
        sbx,
        f"mkdir -p {q(mnt)}/from-sbx/nested && printf 'hi from sandbox' > {q(mnt)}/from-sbx/nested/a.txt",
        user,
    )
    sh(
        sbx,
        f"dd if=/dev/urandom of={q(mnt)}/from-sbx/rand.bin bs=1M count=2 status=none && sync",
        user,
    )
    sbx_sum = sh(sbx, f"sha256sum {q(mnt)}/from-sbx/rand.bin", user).stdout.split()[0]

    def check():
        assert vol.read_file("from-sbx/nested/a.txt") == "hi from sandbox"
        assert vol.get_info("from-sbx/rand.bin").size == 2 * MiB

    eventually(check, VISIBILITY_TIMEOUT)
    api_sum = volume_sha256(vol, "from-sbx/rand.bin")
    assert api_sum == sbx_sum
    assert {e.name for e in vol.list("from-sbx")} == {"nested", "rand.bin"}


def test_api_write_visible_in_sandbox(mounted, settings):
    vol, sbx, mnt = mounted
    user = settings.sandbox_user
    size = MiB + 17
    vol.write_file(
        "from-api/data.bin", io.BufferedReader(PatternReader(size, seed=11)), force=True
    )
    vol.write_file("from-api/hello.txt", "hello from api", mode=0o640)

    def check():
        out = sh(sbx, f"cat {q(mnt)}/from-api/hello.txt", user, check=False)
        assert out.stdout == "hello from api"

    eventually(check, VISIBILITY_TIMEOUT)
    digest = sh(sbx, f"sha256sum {q(mnt)}/from-api/data.bin", user).stdout.split()[0]
    assert digest == pattern_sha256(size, seed=11)
    mode = sh(sbx, f"stat -c %a {q(mnt)}/from-api/hello.txt", user).stdout.strip()
    assert mode == "640"


def test_api_metadata_changes_visible_in_sandbox(mounted, settings):
    vol, sbx, mnt = mounted
    user = settings.sandbox_user
    vol.write_file("meta.txt", "x")
    vol.update_metadata("meta.txt", uid=2000, gid=3000, mode=0o604)

    def check():
        out = sh(sbx, f"stat -c '%u %g %a' {q(mnt)}/meta.txt", user).stdout.strip()
        assert out == "2000 3000 604"

    eventually(check, VISIBILITY_TIMEOUT)


def test_sandbox_metadata_visible_via_api(mounted, settings):
    vol, sbx, mnt = mounted
    user = settings.sandbox_user
    sh(sbx, f"echo x > {q(mnt)}/owned && chmod 0751 {q(mnt)}/owned", user)
    if user == "root":
        sh(sbx, f"chown 1500:1600 {q(mnt)}/owned", user)

    def check():
        info = vol.get_info("owned")
        assert info.mode & 0o777 == 0o751
        if user == "root":
            assert (info.uid, info.gid) == (1500, 1600)

    eventually(check, VISIBILITY_TIMEOUT)


def test_symlink_created_in_sandbox(mounted, settings):
    vol, sbx, mnt = mounted
    user = settings.sandbox_user
    sh(
        sbx,
        f"mkdir -p {q(mnt)}/real && echo target > {q(mnt)}/real/f && ln -s real {q(mnt)}/link && ln -s real/f {q(mnt)}/flink",
        user,
    )

    def check():
        entries = {e.name: e for e in vol.list()}
        assert entries["link"].type is VolumeFileType.SYMLINK
        assert entries["flink"].type is VolumeFileType.SYMLINK

    eventually(check, VISIBILITY_TIMEOUT)

    link = vol.get_info("link", follow_symlinks=False)
    assert link.type is VolumeFileType.SYMLINK
    assert link.target == "real"
    assert vol.get_info("link", follow_symlinks=True).type is VolumeFileType.DIRECTORY

    # Writes never replace a symlink, even with force.
    with pytest.raises(VolumeException):
        vol.write_file("flink", "replaced", force=True)


def test_rename_and_remove_via_api_visible_in_sandbox(mounted, settings):
    vol, sbx, mnt = mounted
    user = settings.sandbox_user
    sh(
        sbx,
        f"mkdir -p {q(mnt)}/d && echo 1 > {q(mnt)}/d/one && echo 2 > {q(mnt)}/two",
        user,
    )
    eventually(
        lambda: _assert(vol.exists("d/one") and vol.exists("two")), VISIBILITY_TIMEOUT
    )

    vol.rename("d/one", "d/uno")
    vol.remove("two")

    def check():
        out = sh(
            sbx, f"ls -1 {q(mnt)}/d; test ! -e {q(mnt)}/two && echo gone", user
        ).stdout
        assert out.split() == ["uno", "gone"]

    eventually(check, VISIBILITY_TIMEOUT)


def test_two_sandboxes_share_volume(tracker, volume, settings):
    user, mnt = settings.sandbox_user, settings.mount_path
    a = tracker.create_sandbox({mnt: volume})
    b = tracker.create_sandbox({mnt: volume.name})  # mount by name

    sh(a, f"echo from-a > {q(mnt)}/a.txt && sync", user)
    eventually(
        lambda: _assert(
            sh(b, f"cat {q(mnt)}/a.txt", user, check=False).stdout.strip() == "from-a"
        ),
        VISIBILITY_TIMEOUT,
    )

    sh(b, f"echo from-b >> {q(mnt)}/a.txt && mkdir -p {q(mnt)}/b-dir && sync", user)

    def a_sees_b():
        out = sh(
            a,
            f"cat {q(mnt)}/a.txt; test -d {q(mnt)}/b-dir && echo dir-ok",
            user,
            check=False,
        ).stdout
        assert out.split() == ["from-a", "from-b", "dir-ok"]

    eventually(a_sees_b, VISIBILITY_TIMEOUT)
    eventually(
        lambda: _assert(volume.read_file("a.txt") == "from-a\nfrom-b\n"),
        VISIBILITY_TIMEOUT,
    )

    sh(a, f"rm {q(mnt)}/a.txt && sync", user)
    eventually(
        lambda: _assert(
            sh(b, f"test -e {q(mnt)}/a.txt", user, check=False).exit_code != 0
        ),
        VISIBILITY_TIMEOUT,
    )


def test_two_sandboxes_write_concurrently(tracker, volume, settings):
    user, mnt = settings.sandbox_user, settings.mount_path
    sbxs = [tracker.create_sandbox({mnt: volume}) for _ in range(2)]
    handles = [
        s.commands.run(
            f"mkdir -p {q(mnt)}/w{i} && for n in $(seq 1 200); do echo $n > {q(mnt)}/w{i}/f$n; done && sync",
            user=user,
            background=True,
        )
        for i, s in enumerate(sbxs)
    ]
    for h in handles:
        assert h.wait().exit_code == 0

    def check():
        for i in range(2):
            assert len(volume.list(f"w{i}", limit=1000)) == 200
        for i, s in enumerate(sbxs):
            other = 1 - i
            count = sh(s, f"ls {q(mnt)}/w{other} | wc -l", user).stdout.strip()
            assert count == "200"

    eventually(check, VISIBILITY_TIMEOUT)
    assert volume.read_file("w1/f137").strip() == "137"


def test_data_persists_across_sandboxes(tracker, volume, settings):
    user, mnt = settings.sandbox_user, settings.mount_path
    first = tracker.create_sandbox({mnt: volume})
    sh(
        first,
        f"dd if=/dev/urandom of={q(mnt)}/keep.bin bs=1M count=4 status=none && sync",
        user,
    )
    digest = sh(first, f"sha256sum {q(mnt)}/keep.bin", user).stdout.split()[0]
    tracker.kill_sandbox(first)

    second = tracker.create_sandbox({mnt: volume})
    assert sh(second, f"sha256sum {q(mnt)}/keep.bin", user).stdout.split()[0] == digest
    assert volume_sha256(volume, "keep.bin") == digest


def test_mount_multiple_volumes(tracker, settings):
    user, mnt = settings.sandbox_user, settings.mount_path
    v1 = tracker.create_volume("multi-1")
    v2 = tracker.create_volume("multi-2")
    sbx = tracker.create_sandbox({f"{mnt}-1": v1, f"{mnt}-2": v2})

    sh(
        sbx,
        f"echo one > {q(mnt + '-1')}/f && echo two > {q(mnt + '-2')}/f && sync",
        user,
    )
    eventually(
        lambda: _assert(v1.read_file("f") == "one\n" and v2.read_file("f") == "two\n"),
        VISIBILITY_TIMEOUT,
    )
    assert [e.name for e in v1.list()] == ["f"]


def test_destroy_mounted_volume_conflicts(tracker, volume, settings, api):
    sbx = tracker.create_sandbox({settings.mount_path: volume})

    with pytest.raises(VolumeException) as exc:
        Volume.destroy(volume.volume_id, **api)
    assert_status(exc.value, 409)
    assert Volume.get_info(volume.volume_id, **api).name == volume.name

    tracker.kill_sandbox(sbx)
    assert tracker.destroy_volume(volume.volume_id) is True


def test_mount_survives_pause_resume(tracker, volume, settings):
    user, mnt = settings.sandbox_user, settings.mount_path
    sbx = tracker.create_sandbox({mnt: volume})
    sh(sbx, f"echo before > {q(mnt)}/p.txt && sync", user)

    try:
        sbx.pause()
    except Exception as e:  # noqa: BLE001 - pause is optional per environment
        pytest.skip(f"pause not supported here: {e}")

    with pytest.raises(VolumeException) as exc:
        Volume.destroy(volume.volume_id, **settings.api_params())
    assert_status(exc.value, 409)  # a paused sandbox still holds the volume

    volume.write_file("while-paused.txt", "api", force=True)
    sbx.connect()
    out = sh(sbx, f"cat {q(mnt)}/p.txt {q(mnt)}/while-paused.txt", user).stdout
    assert out.split() == ["before", "api"]


def test_mount_missing_volume_fails(tracker, settings):
    with pytest.raises(Exception):
        tracker.create_sandbox(
            {settings.mount_path: "sdk-e2e-volume-that-does-not-exist"}
        )


# --- helpers ---------------------------------------------------------------


def _assert(condition: bool) -> None:
    assert condition


def volume_sha256(vol, path: str) -> str:
    return sha256_of(vol.read_file(path, format="stream"))
