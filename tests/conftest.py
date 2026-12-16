"""
Shared pytest configuration.

Command-line options must be registered in the top-level conftest, otherwise
`pytest tests/` would reject them before `tests/e2e/volume/conftest.py` is loaded.
The options and the perf summary belong to the volume e2e suite in `tests/e2e/volume/`.
"""

import json
import os


from tests.e2e.volume.support import (
    FLAGS,
    OPTIONS,
    PERF_RESULTS,
    get_option,
    load_settings,
)


def pytest_addoption(parser):
    group = parser.getgroup("volume-e2e", "UCloud Sandbox volume e2e tests")
    for name, env, default, help_text in OPTIONS:
        suffix = f", default {default}" if default else ""
        group.addoption(name, default=None, help=f"{help_text} (env {env}{suffix})")
    for name, env, help_text in FLAGS:
        group.addoption(
            name, action="store_true", default=False, help=f"{help_text} (env {env}=1)"
        )


def pytest_configure(config):
    for marker in (
        "e2e: talks to a real UCloud Sandbox environment",
        "sandbox: creates sandboxes that mount volumes",
        "capacity: fills a volume up to its capacity limit",
        "slow: uploads more than 1 GiB through the API, needs --e2e-slow",
        "perf: measures IO performance and adds rows to the perf report",
    ):
        config.addinivalue_line("markers", marker)
    config.stash[PERF_RESULTS] = []


def pytest_report_header(config):
    settings = load_settings(config)
    if settings is None:
        return "volume e2e: disabled (needs UCLOUD_SANDBOX_API_KEY and tests/e2e selected, or --e2e)"
    return (
        f"volume e2e: domain={settings.effective_domain} "
        f"volume_api_url={os.getenv('UCLOUD_SANDBOX_VOLUME_API_URL') or 'default'} "
        f"insecure_http={os.getenv('UCLOUD_SANDBOX_INSECURE_HTTP') or 'false'} "
        f"slow={settings.slow}"
    )


def pytest_terminal_summary(terminalreporter, config):
    results = config.stash.get(PERF_RESULTS, [])
    if not results:
        return

    tr = terminalreporter
    tr.section("volume IO performance")
    headers = ("scenario", "metric", "value", "unit", "detail")
    rows = [
        (r["scenario"], r["metric"], f"{r['value']:.2f}", r["unit"], r["detail"])
        for r in results
    ]
    widths = [max(len(str(x)) for x in col) for col in zip(headers, *rows)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    tr.write_line(fmt.format(*headers))
    tr.write_line(fmt.format(*("-" * w for w in widths)))
    for row in rows:
        tr.write_line(fmt.format(*row))

    report = get_option(config, "--e2e-perf-report")
    if report:
        with open(report, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        tr.write_line(f"perf report written to {report}")
