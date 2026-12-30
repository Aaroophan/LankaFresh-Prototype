"""Default-off live integration gate and metadata-only test evidence."""

import json
import os
import re
import socket
import sys
from pathlib import Path

import pytest

from lanka_fresh_common.time_utils import utc_timestamp

ROOT = Path(__file__).resolve().parents[1]


def pytest_addoption(parser):
    group = parser.getgroup("Lanka Fresh acceptance")
    group.addoption("--lf-live", action="store_true", help="Allow Task 5 live acceptance tests.")
    group.addoption("--lf-run-id", help="Fresh run ID (1-40 ASCII letters/digits/hyphens).")
    group.addoption("--lf-account", default=os.environ.get("TF_VAR_expected_account_id"))
    group.addoption("--lf-profile", default="lanka-fresh-terraform")
    group.addoption("--lf-outputs-file", type=Path, default=None)
    group.addoption("--lf-report", help="New JSON evidence filename in evidence/raw/.")


def pytest_configure(config):
    live = config.getoption("--lf-live")
    if live:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,39}", config.getoption("--lf-run-id") or ""):
            raise pytest.UsageError("--lf-live requires a fresh --lf-run-id.")
        if not re.fullmatch(r"[0-9]{12}", config.getoption("--lf-account") or ""):
            raise pytest.UsageError("--lf-live requires a verified --lf-account or TF_VAR_expected_account_id.")
        if not config.getoption("--lf-report"):
            raise pytest.UsageError("--lf-live requires a new --lf-report filename.")
    config._lf_results = {}
    config._lf_selected = []
    config._lf_report_handle = None
    config._lf_started = utc_timestamp()
    name = config.getoption("--lf-report")
    if name is not None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}\.json", name):
            raise pytest.UsageError("--lf-report must be a simple .json filename.")
        directory = ROOT / "evidence" / "raw"
        if directory.resolve() != ROOT.resolve() / "evidence" / "raw":
            raise pytest.UsageError("Evidence directory must not be redirected.")
        try:
            directory.mkdir(parents=True, exist_ok=True)
            config._lf_report_handle = (directory / name).open("x", encoding="utf-8")
            # A process killed before sessionfinish must not leave a passing report.
            config._lf_report_handle.write('{"complete": false}\n')
            config._lf_report_handle.flush()
        except OSError:
            raise pytest.UsageError("Cannot reserve new evidence file; choose a new name.") from None


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    live = config.getoption("--lf-live")
    if live and any(not item.get_closest_marker("integration") for item in items):
        raise pytest.UsageError("Select tests/integration only with --lf-live.")
    if not live:
        for item in items:
            if item.get_closest_marker("integration"):
                item.add_marker(pytest.mark.skip(reason="Live AWS tests require --lf-live in Task 5."))
    config._lf_selected = [item.nodeid for item in items]


@pytest.fixture(autouse=True)
def no_network_by_default(request, monkeypatch, tmp_path):
    """Block in-process network connections and real credential discovery offline.

    Stubber and isolated local packaging subprocesses remain usable. This is a
    test safety guard, not an OS sandbox for arbitrary subprocesses.
    """
    if request.config.getoption("--lf-live") and request.node.get_closest_marker("integration"):
        return

    def blocked(*args, **kwargs):
        pytest.fail("Unexpected network access during an offline test.", pytrace=False)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN",
                 "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_ROLE_ARN", "AWS_CONTAINER_CREDENTIALS_FULL_URI",
                 "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_AUTHORIZATION_TOKEN",
                 "AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE", "AWS_SECURITY_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-aws-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-aws-credentials"))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    result = item.config._lf_results.setdefault(item.nodeid, {})
    # Never store tracebacks, request headers, captured logs, parameter values
    # outside the synthetic test node IDs, or provider exception messages.
    result[report.when] = {"outcome": report.outcome, "seconds": round(report.duration, 4)}


def pytest_sessionfinish(session, exitstatus):
    config = session.config
    handle = getattr(config, "_lf_report_handle", None)
    if handle is None:
        return
    rows = []
    counts = dict(passed=0, failed=0, skipped=0, notRun=0)
    for nodeid in config._lf_selected:
        phases = config._lf_results.get(nodeid, {})
        outcomes = {p["outcome"] for p in phases.values()}
        if "failed" in outcomes:
            status = "failed"
        elif "skipped" in outcomes:
            status = "skipped"
        elif phases.get("call", {}).get("outcome") == "passed" and phases.get("teardown", {}).get("outcome") == "passed":
            status = "passed"
        else:
            status = "notRun"
        counts[status] += 1
        rows.append({"test": nodeid, "status": status, "phases": phases})
    result = {"complete": counts["notRun"] == 0 and int(exitstatus) in (0, 1),
              "mode": "LIVE" if config.getoption("--lf-live") else "OFFLINE",
              "runId": config.getoption("--lf-run-id") if config.getoption("--lf-live") else None,
              "pythonVersion": sys.version.split()[0], "pytestVersion": pytest.__version__,
              "startedAt": config._lf_started, "finishedAt": utc_timestamp(),
              "exitCode": int(exitstatus), "selected": len(rows), "counts": counts,
              "tests": rows}
    try:
        handle.seek(0)
        handle.truncate()
        json.dump(result, handle, indent=2, allow_nan=False)
        handle.write("\n")
    finally:
        handle.close()
