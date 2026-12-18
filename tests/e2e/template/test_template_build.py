"""Template building: copy, commands, envs, workdir, ready commands, inheritance, failures."""

import shlex

import pytest

from ucloud_sandbox import (
    BuildException,
    InvalidArgumentException,
    Template,
    TemplateBuildStatus,
    TemplateException,
    get_default_base_image,
    wait_for_file,
    wait_for_url,
)

from ..support import sh, unique
from .support import TEMPLATE_TEST_TIMEOUT, wait_for_build_status

pytestmark = pytest.mark.template


def test_build_copy_and_run_cmd(tracker, template_tracker, settings, tmp_path):
    user = settings.sandbox_user
    content_marker = unique("copied")
    script_marker = unique("script")
    (tmp_path / "hello.txt").write_text(content_marker, encoding="utf-8")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "run.sh").write_text(
        f"#!/bin/sh\nprintf '%s' {shlex.quote(script_marker)}\n",
        encoding="utf-8",
    )

    template = (
        Template(file_context_path=tmp_path)
        .from_base_image()
        .make_dir("/opt/e2e/copy", user="root")
        .copy("hello.txt", "/opt/e2e/copy/hello.txt", force_upload=True)
        .copy(
            "scripts/run.sh",
            "/opt/e2e/copy/run.sh",
            force_upload=True,
            mode=0o755,
        )
        .run_cmd(
            "cat /opt/e2e/copy/hello.txt > /opt/e2e/copy/build-output.txt",
            user="root",
        )
    )
    built = template_tracker.build(template, label="copy-run")

    assert built.template_id
    assert built.build_info.build_id

    sbx = tracker.create_sandbox(template=built.name, timeout=120)
    assert sbx.files.read("/opt/e2e/copy/hello.txt", user=user) == content_marker
    assert (
        sbx.files.read("/opt/e2e/copy/build-output.txt", user=user) == content_marker
    )

    result = sh(sbx, "/opt/e2e/copy/run.sh", user)
    assert result.stdout == script_marker
    assert sh(sbx, "stat -c %a /opt/e2e/copy/run.sh", user).stdout.strip() == "755"


def test_build_set_envs(tracker, template_tracker, settings):
    user = settings.sandbox_user
    marker = unique("env")
    template = (
        Template()
        .from_base_image()
        .set_envs(
            {
                "E2E_TEMPLATE_ENV": marker,
                "E2E_TEMPLATE_SECOND": "second",
            }
        )
        .run_cmd(
            'printf "%s|%s" "$E2E_TEMPLATE_ENV" "$E2E_TEMPLATE_SECOND" '
            "> /opt/e2e-env.txt",
            user="root",
        )
    )
    built = template_tracker.build(template, label="env")

    sbx = tracker.create_sandbox(template=built.name, timeout=120)
    assert sbx.files.read("/opt/e2e-env.txt", user=user) == f"{marker}|second"


def test_build_workdir_and_user(tracker, template_tracker, settings):
    user = settings.sandbox_user
    template = (
        Template()
        .from_base_image()
        .make_dir("/opt/e2e-app", user="root")
        .set_workdir("/opt/e2e-app")
        .set_user("root")
        .run_cmd("pwd > pwd.txt && touch relative.txt && id -un > whoami.txt")
    )
    built = template_tracker.build(template, label="workdir")

    sbx = tracker.create_sandbox(template=built.name, timeout=120)
    assert (
        sbx.files.read("/opt/e2e-app/pwd.txt", user=user).strip() == "/opt/e2e-app"
    )
    assert sh(sbx, "test -f /opt/e2e-app/relative.txt", user, check=False).exit_code == 0
    assert sbx.files.read("/opt/e2e-app/whoami.txt", user=user).strip() == "root"


def test_build_file_operations(tracker, template_tracker, settings, tmp_path):
    user = settings.sandbox_user
    marker = unique("ops")
    (tmp_path / "source.txt").write_text(marker, encoding="utf-8")
    (tmp_path / "remove.txt").write_text("remove me", encoding="utf-8")

    template = (
        Template(file_context_path=tmp_path)
        .from_base_image()
        .make_dir("/opt/e2e-ops", user="root")
        .make_dir("/opt/e2e-ops/created", user="root")
        .copy("source.txt", "/opt/e2e-ops/source.txt", force_upload=True)
        .copy("remove.txt", "/opt/e2e-ops/remove.txt", force_upload=True)
        .rename("/opt/e2e-ops/source.txt", "/opt/e2e-ops/renamed.txt", user="root")
        .make_symlink(
            "/opt/e2e-ops/renamed.txt", "/opt/e2e-ops/link.txt", user="root"
        )
        .remove("/opt/e2e-ops/remove.txt", force=True, user="root")
    )
    built = template_tracker.build(template, label="file-ops")

    sbx = tracker.create_sandbox(template=built.name, timeout=120)
    assert sh(sbx, "test -d /opt/e2e-ops/created", user, check=False).exit_code == 0
    assert sh(sbx, "test ! -e /opt/e2e-ops/source.txt", user, check=False).exit_code == 0
    assert sh(sbx, "test ! -e /opt/e2e-ops/remove.txt", user, check=False).exit_code == 0
    assert sh(sbx, "test -L /opt/e2e-ops/link.txt", user, check=False).exit_code == 0
    assert sbx.files.read("/opt/e2e-ops/renamed.txt", user=user) == marker
    assert sbx.files.read("/opt/e2e-ops/link.txt", user=user) == marker


def test_build_start_cmd_with_wait_for_file(tracker, template_tracker, settings):
    """`wait_for_file` gates the build's final readiness check.

    The build runs the start command at the end and re-runs the ready command
    until it exits 0 (there is no built-in ready timeout), so the ready marker
    must be a path the start command can always write. `/tmp` is world-writable
    whatever user the start command runs as; a root-owned directory made with
    `make_dir(user="root")` would leave the ready check looping forever.
    """
    user = settings.sandbox_user
    ready_path = "/tmp/e2e-start-ready.txt"
    template = (
        Template()
        .from_base_image()
        .set_start_cmd(
            f"touch {ready_path} && exec sleep infinity",
            wait_for_file(ready_path),
        )
    )
    built = template_tracker.build(template, label="ready-file")

    sbx = tracker.create_sandbox(template=built.name, timeout=120)
    assert sh(sbx, f"test -f {ready_path}", user, check=False).exit_code == 0
    assert sh(sbx, "pgrep -f 'sleep infinity'", user, check=False).exit_code == 0


def test_build_start_cmd_with_wait_for_url(tracker, template_tracker, settings):
    user = settings.sandbox_user
    template = (
        Template()
        .from_base_image()
        .make_dir("/opt/e2e-www", mode=0o755, user="root")
        .run_cmd("printf ready > /opt/e2e-www/index.html", user="root")
        .run_cmd("chmod 644 /opt/e2e-www/index.html", user="root")
        .set_start_cmd(
            "python3 -m http.server 8000 --directory /opt/e2e-www",
            wait_for_url("http://127.0.0.1:8000/", 200),
        )
    )
    built = template_tracker.build(template, label="ready-url")

    sbx = tracker.create_sandbox(template=built.name, timeout=120)
    result = sh(sbx, "curl -sSf http://127.0.0.1:8000/", user, timeout=30)
    assert result.stdout.strip() == "ready"
    assert sh(sbx, "pgrep -f 'http.server 8000'", user, check=False).exit_code == 0


@pytest.mark.timeout(2 * TEMPLATE_TEST_TIMEOUT)
def test_build_from_template(tracker, template_tracker, settings, tmp_path):
    user = settings.sandbox_user
    base_marker = unique("base")
    extra_marker = unique("extra")
    (tmp_path / "base.txt").write_text(base_marker, encoding="utf-8")
    (tmp_path / "extra.txt").write_text(extra_marker, encoding="utf-8")

    base = template_tracker.build(
        Template(file_context_path=tmp_path)
        .from_base_image()
        .make_dir("/opt/e2e-inherit", user="root")
        .copy("base.txt", "/opt/e2e-inherit/base.txt", force_upload=True)
        .run_cmd(
            "cat /opt/e2e-inherit/base.txt > /opt/e2e-inherit/base-copy.txt",
            user="root",
        ),
        label="base",
    )
    derived = template_tracker.build(
        Template(file_context_path=tmp_path)
        .from_template(base.template_id)
        .copy("extra.txt", "/opt/e2e-inherit/extra.txt", force_upload=True)
        .run_cmd(
            "cat /opt/e2e-inherit/extra.txt > /opt/e2e-inherit/extra-copy.txt",
            user="root",
        ),
        label="derived",
    )

    sbx = tracker.create_sandbox(template=derived.name, timeout=120)
    assert sbx.files.read("/opt/e2e-inherit/base.txt", user=user) == base_marker
    assert sbx.files.read("/opt/e2e-inherit/base-copy.txt", user=user) == base_marker
    assert sbx.files.read("/opt/e2e-inherit/extra.txt", user=user) == extra_marker
    assert sbx.files.read("/opt/e2e-inherit/extra-copy.txt", user=user) == extra_marker


def test_build_from_dockerfile(tracker, template_tracker, settings, tmp_path):
    user = settings.sandbox_user
    marker = unique("dockerfile")
    (tmp_path / "hello.txt").write_text(marker, encoding="utf-8")
    dockerfile = (
        f"FROM {get_default_base_image()}\n"
        "RUN mkdir -p /opt/e2e-dockerfile\n"
        "WORKDIR /opt/e2e-dockerfile\n"
        "COPY hello.txt /opt/e2e-dockerfile/hello.txt\n"
        "RUN pwd > pwd.txt && cat hello.txt > run.txt\n"
    )
    template = Template(file_context_path=tmp_path).from_dockerfile(dockerfile)
    built = template_tracker.build(template, label="dockerfile")

    sbx = tracker.create_sandbox(template=built.name, timeout=120)
    assert sbx.files.read("/opt/e2e-dockerfile/hello.txt", user=user) == marker
    assert sbx.files.read("/opt/e2e-dockerfile/run.txt", user=user) == marker
    assert (
        sbx.files.read("/opt/e2e-dockerfile/pwd.txt", user=user).strip()
        == "/opt/e2e-dockerfile"
    )


def test_build_in_background_and_poll_status(tracker, template_tracker, settings):
    user = settings.sandbox_user
    marker = unique("bg")
    template = (
        Template()
        .from_base_image()
        .run_cmd(
            "mkdir -p /opt/e2e-bg && "
            f"printf '%s' {shlex.quote(marker)} > /opt/e2e-bg/value.txt",
            user="root",
        )
    )
    built = template_tracker.build_in_background(template, label="background")
    assert built.template_id
    assert built.build_info.build_id
    assert built.build_info.name == built.name

    status = wait_for_build_status(built.build_info, settings)
    assert status.status is TemplateBuildStatus.READY
    assert status.template_id == built.template_id
    assert status.build_id == built.build_info.build_id
    assert isinstance(status.log_entries, list)

    sbx = tracker.create_sandbox(template=built.name, timeout=120)
    assert sbx.files.read("/opt/e2e-bg/value.txt", user=user) == marker


def test_build_failure_raises_build_exception(template_tracker):
    marker = unique("fail")
    template = (
        Template()
        .from_base_image()
        .run_cmd(f"echo {shlex.quote(marker)} >&2; exit 1", user="root")
    )
    with pytest.raises(BuildException) as exc_info:
        template_tracker.build(template, label="fail")
    assert str(exc_info.value).strip()


def test_template_builder_validation(tmp_path):
    with pytest.raises(InvalidArgumentException):
        Template().from_image("ubuntu:22.04", username="only-user")
    with pytest.raises(InvalidArgumentException):
        Template().from_image("ubuntu:22.04", password="only-password")
    with pytest.raises(TemplateException):
        Template(file_context_path=tmp_path).from_base_image().copy(
            "/etc/passwd", "/etc/passwd"
        )
    with pytest.raises(TemplateException):
        Template(file_context_path=tmp_path).from_base_image().copy(
            "../outside.txt", "/tmp/outside.txt"
        )
    with pytest.raises(TemplateException):
        Template.build(Template().from_base_image(), name="")
