"""Tests for the command-line entry point."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from perf_glance.collectors.processes import ProcessInfo


def test_dump_groups_names_app_bundles_on_macos(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """--dump-groups names a process after its .app bundle, like the live view."""
    from perf_glance.__main__ import run_dump_groups

    exe_path = str(tmp_path / "Shiny Thing.app" / "Contents" / "MacOS" / "shinyd")
    proc = ProcessInfo(
        pid=10, ppid=1, name="shinyd", exe="shinyd", cpu_pct=0.0, rss_bytes=90_000_000,
        cmdline=exe_path, uid=501, starttime_ticks=0, exe_path=exe_path,
    )
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr("perf_glance.collectors.read_processes", lambda *_: ([proc], {}))

    run_dump_groups(tmp_path / "config.toml")

    assert "Shiny Thing" in capsys.readouterr().out
