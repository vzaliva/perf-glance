"""Replay of sampled macOS process snapshots (sanitized subset) through grouping.

Fixture: tests/fixtures/macos_build_samples.json, extracted from 10 s samples taken
on an Apple-silicon Mac during an opam + Rocq build started by the Codex app,
plus a fixed set of macOS daemons and third-party helpers. Each case stores
its processes, the .app bundle map the TUI would have built (exe_to_app), and the
expected (row, category) per pid. Platform-independent: runs on Linux too.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "macos_build_samples.json"
CASES = json.loads(FIXTURE.read_text())
SIZE_RE = re.compile(r" \(\d+( procs)?\)$")
BUILD_EXES = {"opam", "gnumake", "ocamlrun", "ocamlopt.opt", "clang", "dune", "rocqworker"}


def _config() -> SimpleNamespace:
    return SimpleNamespace(
        generic_parents=None, transparent_runtimes=None, apps=[], tools=None,
        category_overrides=None, other_cpu_max=0.1, other_mem_max=30 << 20,
        default_expanded=[], expand_threshold=0,
    )


def _rows(case: dict) -> tuple[dict[int, tuple[str, str]], dict[int, dict]]:
    from perf_glance.collectors.processes import ProcessInfo
    from perf_glance.grouping import group_processes

    procs = [ProcessInfo(**d) for d in case["processes"]]
    groups = group_processes(procs, 16 * 1024**3, _config(), dict(case["exe_to_app"]))
    rows = {p.pid: (SIZE_RE.sub("", g.name), g.category) for g in groups for p in (g.processes or [])}
    return rows, {d["pid"]: d for d in case["processes"]}


@pytest.mark.parametrize("case", CASES, ids=[c["snapshot"] for c in CASES])
def test_sampled_rows_match_expected(case: dict) -> None:
    rows, _ = _rows(case)
    expected = {int(pid): tuple(v) for pid, v in case["expected"].items()}
    assert rows == expected


@pytest.mark.parametrize("case", CASES, ids=[c["snapshot"] for c in CASES])
def test_sampled_build_in_tool_rows(case: dict) -> None:
    """Every compiler/build process is in a tool row: not under Codex (no
    no_tool_reclaim) and not under "Xcode" (gnumake/clang live in Xcode.app)."""
    rows, procs = _rows(case)
    build = [pid for pid, d in procs.items() if d["exe"].lower() in BUILD_EXES]
    assert build
    for pid in build:
        assert rows[pid][1] == "tool", (procs[pid]["exe"], rows[pid])
    assert all(name != "Xcode" for name, _ in rows.values())


@pytest.mark.parametrize("case", CASES, ids=[c["snapshot"] for c in CASES])
def test_sampled_kernel_only_without_exe_path(case: dict) -> None:
    """Root daemons (empty cmdline for non-root readers) are not lumped into Kernel."""
    rows, procs = _rows(case)
    for pid, (name, _) in rows.items():
        if name == "Kernel":
            assert not procs[pid]["cmdline"] and not procs[pid]["exe_path"], procs[pid]["exe"]
