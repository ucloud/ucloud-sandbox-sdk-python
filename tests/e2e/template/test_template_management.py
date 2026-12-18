"""Template management: exists, tags, and async build."""

import pytest

from ucloud_sandbox import AsyncSandbox, AsyncTemplate, Template, TemplateBuildStatus

from ..support import unique

pytestmark = pytest.mark.template


def test_template_exists_and_tags(template_tracker, settings):
    api = settings.api_params()
    name = template_tracker.name("tags")
    assert Template.exists(name, **api) is False

    template = Template().from_base_image().run_cmd("true", user="root")
    built = template_tracker.build(
        template, name=name, label="tags", tags=["v1"]
    )
    assert Template.exists(name, **api) is True

    tags = {tag.tag for tag in Template.get_tags(built.template_id, **api)}
    assert "v1" in tags

    assigned = Template.assign_tags(
        f"{name}:v1", ["stable", "production"], **api
    )
    assert assigned.build_id
    assert {"stable", "production"}.issubset(set(assigned.tags))

    tags = {tag.tag for tag in Template.get_tags(name, **api)}
    assert {"v1", "stable", "production"}.issubset(tags)

    Template.remove_tags(name, ["production"], **api)
    tags = {tag.tag for tag in Template.get_tags(name, **api)}
    assert "production" not in tags
    assert "stable" in tags


def test_template_exists_unknown_name(settings):
    api = settings.api_params()
    assert Template.exists(unique("missing-template"), **api) is False


@pytest.mark.asyncio
async def test_async_template_build_and_sandbox(template_tracker, settings):
    api = settings.api_params()
    name = template_tracker.name("async")
    template_tracker.reserve(name)
    template = (
        AsyncTemplate()
        .from_base_image()
        .run_cmd(
            "mkdir -p /opt/e2e-async && printf '%s' async-ok > /opt/e2e-async/value.txt",
            user="root",
        )
    )
    build_info = await AsyncTemplate.build(template, name, **api)
    built = template_tracker.register(name, build_info)
    assert built.template_id
    assert await AsyncTemplate.exists(name, **api) is True

    status = await AsyncTemplate.get_build_status(build_info, **api)
    assert status.status is TemplateBuildStatus.READY

    sbx = await AsyncSandbox.create(template=built.name, timeout=120, **api)
    try:
        result = await sbx.commands.run(
            "cat /opt/e2e-async/value.txt", user=settings.sandbox_user
        )
        assert result.stdout == "async-ok"
    finally:
        try:
            await sbx.kill()
        except Exception:  # noqa: BLE001 - best effort cleanup
            pass
