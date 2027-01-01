"""Tests for process grouping."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest


@dataclass
class MockProcess:
    pid: int
    ppid: int
    name: str
    exe: str
    cpu_pct: float
    rss_bytes: int
    cmdline: str
    uid: int = 0
    starttime_ticks: int = 0
    exe_path: str = ""


def _minimal_config(
    generic_parents: list[str] | None = None,
    tools: list | None = None,
    transparent_runtimes: list[str] | None = None,
    category_overrides: dict[str, str] | None = None,
    default_expanded: list[str] | None = None,
    expand_threshold: int = 0,
) -> SimpleNamespace:
    """Create minimal config for group_processes."""
    return SimpleNamespace(
        generic_parents=generic_parents or ["systemd", "init", "bash", "sh"],
        transparent_runtimes=transparent_runtimes or [],
        apps=[],
        tools=tools or [],
        category_overrides=category_overrides or {},
        other_cpu_max=0.1,
        other_mem_max=30 << 20,
        default_expanded=default_expanded or [],
        expand_threshold=expand_threshold,
    )


RAM = 1_000_000_000  # 1 GB


# ── Layer 1: App recognition ────────────────────────────────────────────

def test_group_processes_basic() -> None:
    """Basic grouping produces ProcessGroups."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "firefox", "firefox", 5.0, 100_000_000, "firefox"),
        MockProcess(11, 10, "Web Content", "firefox", 3.0, 50_000_000, "firefox -contentproc ..."),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    assert len(groups) >= 1
    assert any("firefox" in g.name.lower() for g in groups)


def test_electron_app_grouped() -> None:
    """Electron app processes (main + utility + renderer) grouped together."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(100, 1, "cursor", "cursor", 2.0, 200_000_000, "/usr/share/cursor/cursor"),
        MockProcess(101, 100, "cursor", "cursor", 1.0, 100_000_000, "cursor --type=renderer --crashpad-handler-pid=100"),
        MockProcess(102, 100, "cursor", "cursor", 0.5, 50_000_000, "cursor --type=utility"),
        MockProcess(103, 100, "cursor", "cursor", 0.5, 50_000_000, "cursor --type=gpu-process"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    cursor_groups = [g for g in groups if "cursor" in g.name.lower()]
    assert len(cursor_groups) == 1
    assert cursor_groups[0].proc_count == 4
    assert cursor_groups[0].cpu_pct == pytest.approx(4.0)


def test_gecko_app_grouped() -> None:
    """Firefox/Gecko processes grouped by -contentproc cmdline."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "firefox", "firefox", 2.0, 200_000_000, "/usr/bin/firefox"),
        MockProcess(11, 10, "Web Content", "firefox", 1.0, 100_000_000, "firefox -contentproc -isForBrowser ..."),
        MockProcess(12, 10, "Isolated Web Co", "firefox", 0.8, 80_000_000, "firefox -contentproc -isForBrowser ..."),
        MockProcess(13, 10, "WebExtensions", "firefox", 0.2, 40_000_000, "firefox -contentproc -isForBrowser ..."),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    ff = [g for g in groups if "firefox" in g.name.lower()]
    assert len(ff) == 1
    assert ff[0].proc_count == 4


def test_desktop_entry_app_match() -> None:
    """App matched via exe_to_app (desktop entry scan) gets proper name."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "my-custom-app", "my-custom-app", 1.0, 50_000_000, "my-custom-app --some-flag"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, exe_to_app={"my-custom-app": "My Custom App"})
    assert any("My Custom App" in g.name for g in groups)


def test_terminal_children_independent() -> None:
    """Terminals (wezterm-gui) don't absorb their shell children."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(100, 1, "wezterm-gui", "wezterm-gui", 0.5, 100_000_000, "wezterm-gui"),
        MockProcess(101, 100, "fish", "fish", 0.1, 10_000_000, "fish"),
        MockProcess(102, 101, "vim", "vim", 0.3, 30_000_000, "vim file.py"),
    ]
    config = _minimal_config(generic_parents=["systemd", "init", "bash", "sh", "fish"])
    groups = group_processes(processes, RAM, config, None)
    wezterm = [g for g in groups if "wezterm" in g.name.lower()]
    assert len(wezterm) == 1
    # vim should NOT be inside the WezTerm group
    assert wezterm[0].proc_count <= 1 or not any(
        p.name == "vim" for p in (wezterm[0].processes or [])
    )


def test_multi_user_same_app() -> None:
    """Same app by different UIDs forms separate groups."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "firefox", "firefox", 5.0, 200_000_000, "firefox", uid=1000),
        MockProcess(20, 1, "firefox", "firefox", 3.0, 150_000_000, "firefox", uid=1001),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    ff = [g for g in groups if "firefox" in g.name.lower()]
    # Should be 2 separate groups (different users)
    assert len(ff) == 2


# ── Layer 2: Tool grouping ──────────────────────────────────────────────

def test_tool_group_by_exe() -> None:
    """Tool patterns group by exe regardless of tree."""
    from perf_glance.grouping.process_groups import group_processes
    from perf_glance.grouping.patterns import ToolPattern

    processes = [
        MockProcess(100, 50, "cc1", "cc1", 10.0, 50_000_000, "cc1"),
        MockProcess(101, 60, "cc1", "cc1", 12.0, 60_000_000, "cc1"),
    ]
    config = _minimal_config(tools=[ToolPattern(exe="cc1", name="GCC", category="compiler")])
    groups = group_processes(processes, RAM, config, None)
    assert len(groups) == 1
    assert groups[0].proc_count == 2
    assert groups[0].cpu_pct == 22.0
    assert groups[0].mem_bytes == 110_000_000


def test_tool_reclaim_from_app() -> None:
    """Layer 2 tools reclaim processes from Layer 1 tree."""
    from perf_glance.grouping.process_groups import group_processes

    # firefox (app) -> bash -> lake (tool): lake should go to tool group, not Firefox
    processes = [
        MockProcess(100, 1, "firefox", "firefox", 1.0, 100_000_000, "firefox"),
        MockProcess(101, 100, "bash", "bash", 0.1, 10_000_000, "bash"),
        MockProcess(102, 101, "lake", "lake", 50.0, 200_000_000, "lake build"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    tool_groups = [g for g in groups if g.category == "tool"]
    assert len(tool_groups) >= 1
    assert any("ake" in g.name for g in groups)


def test_tool_reclaimed_from_claude() -> None:
    """Builds started by Claude go to their tool groups (Claude has no no_tool_reclaim)."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(100, 1, "claude", "claude", 1.0, 100_000_000, "claude"),
        MockProcess(101, 100, "bash", "bash", 0.1, 10_000_000, "bash"),
        MockProcess(102, 101, "lean", "lean", 50.0, 200_000_000, "lean Foo.lean"),
        MockProcess(103, 101, "lake", "lake", 20.0, 80_000_000, "lake build"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)

    claude = [g for g in groups if g.category == "app" and g.name.lower() == "claude"]
    assert len(claude) == 1
    claude_exes = {(p.exe or "").lower() for p in (claude[0].processes or [])}
    assert "lean" not in claude_exes
    assert "lake" not in claude_exes

    tool_exes = {(p.exe or "").lower() for g in groups if g.category == "tool" for p in (g.processes or [])}
    assert tool_exes == {"lean", "lake"}


def test_opam_build_reclaimed_from_claude() -> None:
    """opam/Rocq build started by Claude: suffixed OCaml binaries (ocamlopt.opt),
    Rocq 9 rocqworker, and opam's bwrap sandbox land in tool groups, not Claude."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(100, 1, "claude", "claude", 1.0, 100_000_000, "claude"),
        MockProcess(101, 100, "bash", "bash", 0.1, 10_000_000, "bash"),
        MockProcess(102, 101, "opam", "opam", 10.0, 500_000_000, "opam install --yes rocq-certirocq"),
        MockProcess(103, 102, "bwrap", "bwrap", 0.0, 2_000_000,
                    "bwrap --unshare-net --setenv TMPDIR /opam-tmp --tmpfs /opam-tmp dune build -p rocq-runtime"),
        MockProcess(104, 103, "dune", "dune", 10.0, 170_000_000, "dune build -p rocq-runtime -j 23"),
        MockProcess(105, 104, "ocamlopt.opt", "/home/u/.opam/sw/bin/ocamlopt.opt", 100.0, 150_000_000,
                    "/home/u/.opam/sw/bin/ocamlopt.opt -c -impl interp/notation_ops.ml"),
        MockProcess(106, 102, "make", "make", 0.0, 4_000_000, "make -j 23"),
        MockProcess(107, 106, "sh", "sh", 0.0, 2_000_000, '/bin/sh -c "rocq" compile -q Foo.v'),
        MockProcess(108, 107, "rocqworker", "/home/u/.opam/sw/lib/rocq-runtime/rocqworker", 100.0, 400_000_000,
                    "/home/u/.opam/sw/lib/rocq-runtime/rocqworker --kind=compile -q Foo.v"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)

    claude = [g for g in groups if g.category == "app" and g.name.lower() == "claude"]
    claude_pids = {p.pid for g in claude for p in (g.processes or [])}
    assert not claude_pids & {102, 103, 104, 105, 106, 108}

    tool_of = {p.pid: g.name for g in groups if g.category == "tool" for p in (g.processes or [])}
    assert tool_of[105] == "OCaml"
    assert tool_of[108] == "Rocq"
    assert tool_of[103] == tool_of[102]  # sandbox joins the opam row


def test_rocq_server_split_from_rocq_build() -> None:
    """vsrocq language server gets its own 'Rocq server' row (build = false)."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "vsrocqtop", "vsrocqtop", 5.0, 300_000_000, "vsrocqtop"),
        MockProcess(11, 10, "vsrocqtop_proof_", "vsrocqtop_proof_worker.opt", 50.0, 300_000_000,
                    "vsrocqtop_proof_worker.opt --kind=proof"),
        MockProcess(12, 1, "rocqworker", "rocqworker", 100.0, 400_000_000, "rocqworker --kind=compile A.v"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    names = {g.name for g in groups if g.category == "tool"}
    assert "Rocq server" in names
    assert "Rocq" in names


def test_tool_not_reclaimed_from_no_reclaim_agent() -> None:
    """Layer 2 should not reclaim tools from apps with no_tool_reclaim = true (Cursor Agent)."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(100, 1, "cursor-agent", "cursor-agent", 1.0, 100_000_000, "cursor-agent"),
        MockProcess(101, 100, "bash", "bash", 0.1, 10_000_000, "bash"),
        MockProcess(102, 101, "lean", "lean", 50.0, 200_000_000, "lean Foo.lean"),
        MockProcess(103, 101, "lake", "lake", 20.0, 80_000_000, "lake build"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)

    agent = [g for g in groups if g.category == "app" and g.name.lower() == "cursor agent"]
    assert len(agent) == 1
    agent_exes = {(p.exe or "").lower() for p in (agent[0].processes or [])}
    assert "lean" in agent_exes
    assert "lake" in agent_exes

    tool_groups = [g for g in groups if g.category == "tool"]
    assert len(tool_groups) == 0


def test_build_reclaimed_from_codex() -> None:
    """Like Claude, Codex (CLI or app-server) does not keep the builds it starts:
    opam/make/OCaml/Rocq land in tool rows, not in the Codex row."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(100, 1, "codex", "codex", 1.0, 100_000_000, "codex app-server --listen unix://"),
        MockProcess(101, 100, "bash", "bash", 0.0, 2_000_000,
                    "/bin/bash -lc opam exec --switch=sw -- make -j4 all"),
        MockProcess(102, 101, "make", "make", 0.0, 4_000_000, "make -j4 all"),
        MockProcess(103, 102, "make", "make", 0.0, 4_000_000, "make -f Makefile.coq real-all"),
        MockProcess(104, 103, "rocqworker", "/home/u/.opam/sw/lib/rocq-runtime/rocqworker", 100.0,
                    400_000_000, "/home/u/.opam/sw/lib/rocq-runtime/rocqworker --kind=compile -q Foo.v"),
        MockProcess(105, 100, "opam", "opam", 5.0, 300_000_000, "opam install --yes rocq-core"),
        MockProcess(106, 105, "ocamlopt.opt", "/home/u/.opam/sw/bin/ocamlopt.opt", 100.0, 150_000_000,
                    "/home/u/.opam/sw/bin/ocamlopt.opt -c foo.ml"),
    ]
    groups = group_processes(processes, RAM, _minimal_config(), None)
    tool_of = {p.pid: g.name for g in groups if g.category == "tool" for p in (g.processes or [])}
    assert tool_of[104] == "Rocq"
    assert tool_of[106] == "OCaml"
    assert tool_of[105].startswith("opam")
    assert tool_of[102].startswith("Make") and tool_of[103].startswith("Make")
    codex = [g for g in groups if g.category == "app" and g.name == "Codex"]
    codex_pids = {p.pid for g in codex for p in (g.processes or [])}
    assert 100 in codex_pids
    assert not codex_pids & {102, 103, 104, 105, 106}


def test_tool_not_reclaimed_from_cursor_gui() -> None:
    """Layer 2 should not reclaim tools from Cursor (GUI AI host app)."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(100, 1, "cursor", "cursor", 1.0, 100_000_000, "cursor"),
        MockProcess(101, 100, "bash", "bash", 0.1, 10_000_000, "bash"),
        MockProcess(102, 101, "lean", "lean", 50.0, 200_000_000, "lean Foo.lean"),
        MockProcess(103, 101, "lake", "lake", 20.0, 80_000_000, "lake build"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)

    cursor = [g for g in groups if g.category == "app" and g.name.lower() == "cursor"]
    assert len(cursor) == 1
    cursor_exes = {(p.exe or "").lower() for p in (cursor[0].processes or [])}
    assert "lean" in cursor_exes
    assert "lake" in cursor_exes

    tool_groups = [g for g in groups if g.category == "tool"]
    assert len(tool_groups) == 0


def test_tool_build_label() -> None:
    """Multiple tool procs get a '<name> (N procs)' label."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(i, 1, "lean", "lean", 5.0, 50_000_000, f"lean file{i}.lean")
        for i in range(10, 15)
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    lean = [g for g in groups if "lean" in g.name.lower()]
    assert len(lean) == 1
    assert lean[0].name == "Lean (5 procs)"
    assert lean[0].proc_count == 5


def test_lean_coq_ocaml_patterns() -> None:
    """Built-in patterns recognize Lean, Coq/Rocq, OCaml tools."""
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    rules = load_grouping_rules_cached()
    tool_exes = {p.exe.lower() for p in rules.tools}
    for exe in ["lean", "lake", "leanc", "coqc", "coqtop", "rocq", "rocqc",
                "ocamlopt", "ocamlc", "dune", "opam"]:
        assert exe in tool_exes, f"{exe} not in rules tools"


# ── Layer 3: System categories ──────────────────────────────────────────

def test_kernel_threads() -> None:
    """Processes with empty cmdline are grouped as Kernel."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(2, 0, "kthreadd", "kthreadd", 0.0, 0, ""),
        MockProcess(10, 2, "kworker/0:0", "", 0.1, 0, ""),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    kernel = [g for g in groups if g.name == "Kernel"]
    assert len(kernel) == 1
    assert kernel[0].proc_count == 2


def test_system_categories() -> None:
    """Processes matching system category exe lists get categorized."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "pipewire", "pipewire", 0.5, 20_000_000, "pipewire"),
        MockProcess(11, 1, "wireplumber", "wireplumber", 0.3, 15_000_000, "wireplumber"),
        MockProcess(20, 1, "NetworkManager", "NetworkManager", 0.2, 30_000_000, "NetworkManager"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    audio = [g for g in groups if g.name == "Audio"]
    network = [g for g in groups if g.name == "Network"]
    assert len(audio) == 1
    assert audio[0].proc_count == 2
    assert len(network) == 1
    assert network[0].proc_count == 1


def test_system_category_prefix_match() -> None:
    """exe_prefix matching (e.g. gvfsd-*) works."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "gvfsd-fuse", "gvfsd-fuse", 0.0, 5_000_000, "gvfsd-fuse"),
        MockProcess(11, 1, "gvfsd-metadata", "gvfsd-metadata", 0.0, 5_000_000, "gvfsd-metadata"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    fs = [g for g in groups if g.name == "File Services"]
    assert len(fs) == 1
    assert fs[0].proc_count == 2


def test_category_override() -> None:
    """category_overrides moves a process to a different category."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "my-daemon", "my-daemon", 0.5, 20_000_000, "my-daemon"),
    ]
    config = _minimal_config(category_overrides={"my-daemon": "Network"})
    groups = group_processes(processes, RAM, config, None)
    network = [g for g in groups if g.name == "Network"]
    assert len(network) == 1


def test_category_override_exclude() -> None:
    """category_overrides with empty string excludes from all categories."""
    from perf_glance.grouping.process_groups import group_processes

    # pipewire normally goes to Audio; override to "" excludes it
    processes = [
        MockProcess(10, 1, "pipewire", "pipewire", 0.5, 20_000_000, "pipewire"),
    ]
    config = _minimal_config(category_overrides={"pipewire": ""})
    groups = group_processes(processes, RAM, config, None)
    audio = [g for g in groups if g.name == "Audio"]
    assert len(audio) == 0


# ── Runtime transparency ────────────────────────────────────────────────

def test_runtime_transparency() -> None:
    """Python/node processes use script name as effective exe."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "myscript", "myscript", 0.5, 20_000_000, "myscript"),
        MockProcess(
            11, 1, "python3", "python3", 1.0, 50_000_000,
            "/usr/bin/python3 /usr/bin/myscript",
        ),
    ]
    config = _minimal_config(transparent_runtimes=["python3", "python"])
    groups = group_processes(processes, RAM, config, None)
    myscript = [g for g in groups if "myscript" in g.name.lower()]
    assert len(myscript) == 1
    assert myscript[0].proc_count == 2


def test_runtime_transparency_system_category() -> None:
    """Python script matched to system category via transparent runtime."""
    from perf_glance.grouping.process_groups import group_processes

    # blueman-tray runs as python3 but should match Bluetooth category
    processes = [
        MockProcess(10, 1, "python3", "python3", 0.1, 10_000_000,
                    "/usr/bin/python3 /usr/bin/blueman-tray"),
    ]
    config = _minimal_config(transparent_runtimes=["python3"])
    groups = group_processes(processes, RAM, config, None)
    bt = [g for g in groups if g.name == "Bluetooth"]
    assert len(bt) == 1


# ── Post-processing ─────────────────────────────────────────────────────

def test_dedup_same_name_same_user() -> None:
    """Groups with same name and user are merged."""
    from perf_glance.grouping.process_groups import group_processes

    # Two separate process trees that both resolve to the same catch-all exe name
    processes = [
        MockProcess(10, 1, "myapp", "myapp", 5.0, 100_000_000, "myapp instance1"),
        MockProcess(20, 1, "myapp", "myapp", 3.0, 80_000_000, "myapp instance2"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    myapp = [g for g in groups if "myapp" in g.name.lower()]
    assert len(myapp) == 1
    assert myapp[0].proc_count == 2
    assert myapp[0].cpu_pct == pytest.approx(8.0)


def test_other_bucket() -> None:
    """Low-activity catch-all processes bucketed into 'other (N)'."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "tiny1", "tiny1", 0.01, 1_000_000, "tiny1"),
        MockProcess(11, 1, "tiny2", "tiny2", 0.02, 2_000_000, "tiny2"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    other = [g for g in groups if g.name.startswith("other")]
    assert len(other) == 1
    assert other[0].proc_count == 2


# ── Hierarchy building ──────────────────────────────────────────────────

def _count_tree_nodes(gs: list) -> int:
    """Count total nodes in a ProcessGroup tree."""
    n = 0
    for g in gs:
        n += 1
        n += _count_tree_nodes(g.children)
    return n


def test_app_hierarchy_electron() -> None:
    """Electron app group builds a hierarchical sub-tree from child processes."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(100, 1, "cursor", "cursor", 2.0, 200_000_000, "/usr/share/cursor/cursor"),
        MockProcess(101, 100, "cursor", "cursor", 1.0, 100_000_000, "cursor --type=renderer"),
        MockProcess(102, 100, "cursor", "cursor", 0.5, 50_000_000, "cursor --type=utility"),
        MockProcess(103, 100, "cursor", "cursor", 0.3, 30_000_000, "cursor --type=gpu-process"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    cursor = [g for g in groups if "cursor" in g.name.lower()]
    assert len(cursor) == 1
    assert len(cursor[0].children) >= 1
    # All child processes should appear somewhere in the tree
    assert _count_tree_nodes(cursor[0].children) >= 3


def test_app_hierarchy_gecko() -> None:
    """Gecko app group builds a hierarchical sub-tree from child processes."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "firefox", "firefox", 2.0, 200_000_000, "firefox"),
        MockProcess(11, 10, "Web Content", "firefox", 1.0, 100_000_000, "firefox -contentproc"),
        MockProcess(12, 10, "Web Content", "firefox", 1.5, 80_000_000, "firefox -contentproc"),
        MockProcess(13, 10, "WebExtensions", "firefox", 0.2, 40_000_000, "firefox -contentproc"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    ff = [g for g in groups if "firefox" in g.name.lower()]
    assert len(ff) == 1
    assert len(ff[0].children) >= 1
    # All child processes should appear somewhere in the tree
    assert _count_tree_nodes(ff[0].children) >= 2


def test_tool_hierarchy() -> None:
    """Tool groups with multiple procs get children by exe."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "lean", "lean", 10.0, 100_000_000, "lean file1.lean"),
        MockProcess(11, 1, "lean", "lean", 8.0, 80_000_000, "lean file2.lean"),
        MockProcess(12, 1, "lake", "lake", 1.0, 20_000_000, "lake build"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    tool = [g for g in groups if g.category == "tool"]
    # lean and lake should be in tool groups (possibly merged)
    assert len(tool) >= 1
    # At least one tool group should have children
    has_children = any(len(g.children) > 0 for g in tool)
    assert has_children


def test_system_hierarchy() -> None:
    """System category with multiple procs gets children by exe."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "pipewire", "pipewire", 0.5, 20_000_000, "pipewire"),
        MockProcess(11, 1, "wireplumber", "wireplumber", 0.3, 15_000_000, "wireplumber"),
        MockProcess(12, 1, "pipewire-pulse", "pipewire-pulse", 0.2, 10_000_000, "pipewire-pulse"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    audio = [g for g in groups if g.name == "Audio"]
    assert len(audio) == 1
    assert len(audio[0].children) == 3


def test_group_keys_present_for_top_level_and_children() -> None:
    """Grouping assigns stable group_key to top-level rows and hierarchy children."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(100, 1, "cursor", "cursor", 2.0, 200_000_000, "/usr/share/cursor/cursor"),
        MockProcess(101, 100, "cursor", "cursor", 1.0, 100_000_000, "cursor --type=renderer"),
        MockProcess(102, 100, "cursor", "cursor", 0.5, 50_000_000, "cursor --type=utility"),
    ]
    config = _minimal_config()
    groups = group_processes(processes, RAM, config, None)
    assert len(groups) >= 1
    for g in groups:
        assert g.group_key
        for c in g.children:
            assert c.group_key
            assert c.group_key.startswith(g.group_key + "|sub:")


def test_default_expanded_config() -> None:
    """Groups named in default_expanded start expanded."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "pipewire", "pipewire", 0.5, 20_000_000, "pipewire"),
        MockProcess(11, 1, "wireplumber", "wireplumber", 0.3, 15_000_000, "wireplumber"),
    ]
    config = _minimal_config(default_expanded=["audio"])
    groups = group_processes(processes, RAM, config, None)
    audio = [g for g in groups if g.name == "Audio"]
    assert len(audio) == 1
    assert audio[0].expanded is True


# ── Desktop entry scanning ──────────────────────────────────────────────

def test_parse_exec_basic() -> None:
    """_parse_exec extracts exe basename."""
    from perf_glance.grouping.desktop_entries import _parse_exec

    assert _parse_exec("/usr/bin/firefox %u") == "firefox"
    assert _parse_exec("/usr/share/cursor/cursor %U") == "cursor"
    assert _parse_exec("env VAR=1 /usr/bin/myapp") == "myapp"
    assert _parse_exec("") == ""


def test_parse_exec_env_prefix() -> None:
    """_parse_exec handles env VAR=value prefixes."""
    from perf_glance.grouping.desktop_entries import _parse_exec

    assert _parse_exec('GDK_BACKEND=x11 /usr/bin/slack %U') == "slack"


def test_scan_desktop_entries_nonexistent_dir() -> None:
    """Scanning a nonexistent directory returns empty dict."""
    from perf_glance.grouping.desktop_entries import scan_desktop_entries

    result = scan_desktop_entries(["/nonexistent/path/12345"])
    assert result == {}


def test_scan_desktop_entries_real(tmp_path) -> None:
    """Scanning a directory with .desktop files returns exe->name mapping."""
    from perf_glance.grouping.desktop_entries import scan_desktop_entries

    desktop = tmp_path / "test.desktop"
    desktop.write_text(
        "[Desktop Entry]\nName=Test App\nExec=/usr/bin/testapp %F\nType=Application\n"
    )
    result = scan_desktop_entries([str(tmp_path)])
    assert "testapp" in result
    assert result["testapp"] == "Test App"


# ── Flatten / expand helpers ────────────────────────────────────────────

def test_flatten_collapsed() -> None:
    """Collapsed groups only show top level."""
    from perf_glance.widgets.process_section import _flatten_groups
    from perf_glance.grouping.process_groups import ProcessGroup

    parent = ProcessGroup(
        name="Firefox", proc_count=5, cpu_pct=3.0, mem_bytes=100,
        mem_pct=1.0, children=[
            ProcessGroup(name="Web Content", proc_count=3, cpu_pct=2.0, mem_bytes=60, mem_pct=0.6),
            ProcessGroup(name="GPU", proc_count=1, cpu_pct=0.5, mem_bytes=20, mem_pct=0.2),
        ],
        expanded=False,
    )
    flat = _flatten_groups([parent])
    assert len(flat) == 1
    assert flat[0][0].name == "Firefox"
    assert flat[0][1] == 0  # depth


def test_flatten_expanded() -> None:
    """Expanded groups show children."""
    from perf_glance.widgets.process_section import _flatten_groups
    from perf_glance.grouping.process_groups import ProcessGroup

    parent = ProcessGroup(
        name="Firefox", proc_count=5, cpu_pct=3.0, mem_bytes=100,
        mem_pct=1.0, children=[
            ProcessGroup(name="Web Content", proc_count=3, cpu_pct=2.0, mem_bytes=60, mem_pct=0.6),
            ProcessGroup(name="GPU", proc_count=1, cpu_pct=0.5, mem_bytes=20, mem_pct=0.2),
        ],
        expanded=True,
    )
    flat = _flatten_groups([parent])
    assert len(flat) == 3
    assert flat[0][0].name == "Firefox"
    assert flat[0][1] == 0
    assert flat[1][0].name == "Web Content"
    assert flat[1][1] == 1
    assert flat[2][0].name == "GPU"
    assert flat[2][1] == 1


def test_flatten_text_filter() -> None:
    """Text filter narrows visible rows."""
    from perf_glance.widgets.process_section import _flatten_groups
    from perf_glance.grouping.process_groups import ProcessGroup

    groups = [
        ProcessGroup(name="Firefox", proc_count=5, cpu_pct=3.0, mem_bytes=100, mem_pct=1.0),
        ProcessGroup(name="Cursor", proc_count=3, cpu_pct=1.0, mem_bytes=50, mem_pct=0.5),
    ]
    flat = _flatten_groups(groups, text_filter="fire")
    assert len(flat) == 1
    assert flat[0][0].name == "Firefox"


# ── Config parsing ──────────────────────────────────────────────────────

def test_parse_bytes() -> None:
    """_parse_bytes handles M/G/K suffixes."""
    from perf_glance.config import _parse_bytes

    assert _parse_bytes("30M") == 30 << 20
    assert _parse_bytes("1G") == 1 << 30
    assert _parse_bytes("512K") == 512 << 10
    assert _parse_bytes("1024") == 1024
    assert _parse_bytes("") == 30 << 20  # default


def test_config_grouping_defaults(tmp_path) -> None:
    """Default GroupingConfig has expected values."""
    from perf_glance.config import load_config

    cfg = load_config(tmp_path / "config.toml")
    assert len(cfg.grouping.generic_parents) > 0
    assert len(cfg.grouping.transparent_runtimes) > 0
    assert len(cfg.grouping.apps) > 0
    assert len(cfg.grouping.tools) > 0
    assert cfg.grouping.other_cpu_max == 0.1


# ── Effective exe resolution ────────────────────────────────────────────

def test_effective_exe_normal() -> None:
    """Non-runtime exe returns as-is (lowercased)."""
    from perf_glance.grouping.process_groups import _effective_exe
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    proc = MockProcess(1, 0, "firefox", "firefox", 0, 0, "firefox")
    rules = load_grouping_rules_cached()
    assert _effective_exe(proc, set(), rules.launchers_by_exe) == "firefox"


def test_effective_exe_transparent_runtime() -> None:
    """Transparent runtime resolves to script name."""
    from perf_glance.grouping.process_groups import _effective_exe
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    proc = MockProcess(1, 0, "python3", "python3", 0, 0, "/usr/bin/python3 /usr/bin/blueman-tray")
    rules = load_grouping_rules_cached()
    assert _effective_exe(proc, {"python3"}, rules.launchers_by_exe) == "blueman-tray"


def test_effective_exe_runtime_no_args() -> None:
    """Transparent runtime with no script arg returns runtime name."""
    from perf_glance.grouping.process_groups import _effective_exe
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    proc = MockProcess(1, 0, "python3", "python3", 0, 0, "python3")
    rules = load_grouping_rules_cached()
    assert _effective_exe(proc, {"python3"}, rules.launchers_by_exe) == "python3"


def test_effective_exe_node_retitled_single_argv() -> None:
    """Node CLI that rewrote process.title (argv == [title]) resolves to the title."""
    from perf_glance.grouping.process_groups import _effective_exe
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    proc = MockProcess(1, 0, "pi", "node", 0, 0, "pi")
    rules = load_grouping_rules_cached()
    assert _effective_exe(proc, set(), rules.launchers_by_exe) == "pi"


def test_effective_exe_node_bare_stays_node() -> None:
    """Bare `node` (REPL, argv == ["node"]) keeps the runtime name."""
    from perf_glance.grouping.process_groups import _effective_exe
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    proc = MockProcess(1, 0, "node", "node", 0, 0, "node")
    rules = load_grouping_rules_cached()
    assert _effective_exe(proc, set(), rules.launchers_by_exe) == "node"


def test_effective_exe_node_script_still_wins() -> None:
    """argv[0] fallback must not shadow a real script argument."""
    from perf_glance.grouping.process_groups import _effective_exe
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    proc = MockProcess(1, 0, "node", "node", 0, 0, "node /opt/foo/server.js")
    rules = load_grouping_rules_cached()
    assert _effective_exe(proc, set(), rules.launchers_by_exe) != "node"


def test_pi_grouped_as_app_with_children() -> None:
    """Retitled node `pi` forms its own app group and claims its children."""
    from perf_glance.grouping.process_groups import group_processes

    procs = [
        MockProcess(100, 1, "pi", "node", 1.0, 100_000_000, "pi"),
        MockProcess(101, 100, "rg", "rg", 1.0, 5_000_000, "rg foo"),
    ]
    groups = group_processes(procs, RAM, _minimal_config())
    pi = [g for g in groups if g.name == "pi"]
    assert pi, [g.name for g in groups]
    assert pi[0].proc_count == 2


def test_effective_exe_shell_dash_c_stays_shell_name() -> None:
    """Shell -c payloads are snippets, not executable identities."""
    from perf_glance.grouping.process_groups import _effective_exe
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    proc = MockProcess(1, 0, "bash", "bash", 0, 0, "bash -c 'snap=$(command -v snap); exec tree-sitter'")
    rules = load_grouping_rules_cached()
    assert _effective_exe(proc, set(), rules.launchers_by_exe) == "bash"


def test_effective_exe_fish_dash_c_stays_shell_name() -> None:
    """fish -c payloads should not create synthetic group names."""
    from perf_glance.grouping.process_groups import _effective_exe
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    proc = MockProcess(1, 0, "fish", "fish", 0, 0, "fish -c '2026.02.27-e7d2ef6 --worker'")
    rules = load_grouping_rules_cached()
    assert _effective_exe(proc, set(), rules.launchers_by_exe) == "fish"


def test_effective_exe_cursor_agent_versioned_index_js() -> None:
    """cursor-agent path-based version folders should not become group names."""
    from perf_glance.grouping.process_groups import _effective_exe
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    proc = MockProcess(
        1,
        0,
        "MainThread",
        "node",
        0,
        0,
        "/home/lord/.local/bin/cursor-agent --use-system-ca "
        "/home/lord/.local/share/cursor-agent/versions/2026.02.27-e7d2ef6/index.js",
    )
    rules = load_grouping_rules_cached()
    assert _effective_exe(proc, set(), rules.launchers_by_exe) == "cursor-agent"


def test_match_tool_cmdline_filter_wins_over_exe_only() -> None:
    """cmdline-filtered tool rules take precedence regardless of rule order."""
    from perf_glance.grouping.patterns import ToolPattern
    from perf_glance.grouping.process_groups import _match_tool

    tools = [
        ToolPattern(exe="lean", name="Lean", category="compiler"),
        ToolPattern(exe="lean", name="Lean server", category="lsp", cmdline="--server", build=False),
    ]
    assert _match_tool("lean", tools, "lean --server -Dx=0") == ("Lean server", "lsp", False)
    assert _match_tool("lean", tools, "lean Foo.lean") == ("Lean", "compiler", True)
    assert _match_tool("lake", tools, "lake --server") is None


def test_match_tool_exe_regex() -> None:
    """exe_regex full-matches (case-insensitive) as an alternative to exact exe."""
    from perf_glance.grouping.patterns import ToolPattern
    from perf_glance.grouping.process_groups import _match_tool

    tools = [ToolPattern(exe="gcc", name="GCC", exe_regex=r"(.+-)?gcc(-\d+(\.\d+)*)?")]
    for exe in ("gcc", "gcc-15", "x86_64-linux-gnu-gcc-15", "aarch64-linux-gnu-gcc", "GCC-14.2"):
        assert _match_tool(exe, tools) is not None, exe
    for exe in ("gcc-ar", "x86_64-linux-gnu-gcc-ar-15", "xgccx", "", "gccgo"):
        assert _match_tool(exe, tools) is None, exe
    regex_only = [ToolPattern(exe="", name="GCC", exe_regex=r"gcc(-\d+)?")]
    assert _match_tool("gcc-15", regex_only) is not None
    assert _match_tool("", regex_only) is None  # empty exe must not match exe=""


def test_builtin_gcc_rules_match_debian_driver_names() -> None:
    """Builtin rules: Debian/Ubuntu versioned gcc/g++ drivers land in GCC."""
    from perf_glance.grouping.process_groups import _match_tool
    from perf_glance.grouping.rules_loader import load_grouping_rules_cached

    tools = load_grouping_rules_cached().tools
    for exe in ("x86_64-linux-gnu-gcc-15", "x86_64-linux-gnu-g++-15", "g++-14", "gcc", "g++"):
        m = _match_tool(exe, tools)
        assert m is not None and m[0] == "GCC", exe


def test_lean_server_separate_from_lean_build() -> None:
    """Builtin rules: Lean language server gets its own unsuffixed group; builds stay 'build'."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(100, 1, "claude", "claude", 1.0, 100_000_000, "claude"),
        MockProcess(101, 100, "lake", "lake", 0.0, 50_000_000, "/x/bin/lake serve -- -Dserver.reportDelayMs=0"),
        MockProcess(102, 101, "lean", "lean", 0.0, 900_000_000, "/x/bin/lean --server -Dserver.reportDelayMs=0"),
        MockProcess(103, 102, "lean", "lean", 0.0, 800_000_000, "/x/bin/lean --worker file:///a.lean"),
        MockProcess(104, 100, "bash", "bash", 0.0, 1_000_000, "bash"),
        MockProcess(105, 104, "lean", "lean", 50.0, 200_000_000, "lean A.lean"),
        MockProcess(106, 104, "lean", "lean", 40.0, 200_000_000, "lean B.lean"),
    ]
    groups = group_processes(processes, RAM, _minimal_config(), None)
    names = {g.name: g for g in groups if g.category == "tool"}
    assert "Lean server" in names
    assert names["Lean server"].proc_count == 3
    assert "Lean (2 procs)" in names


def test_rust_and_go_servers_separate_from_builds() -> None:
    """Builtin rules: rust-analyzer/gopls get '<Lang> server' rows, distinct from compiler builds."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(200, 1, "rust-analyzer", "rust-analyzer", 5.0, 900_000_000, "rust-analyzer"),
        MockProcess(201, 200, "rust-analyzer-proc-macro-srv", "rust-analyzer-proc-macro-srv",
                    0.0, 50_000_000, "rust-analyzer-proc-macro-srv"),
        MockProcess(202, 1, "rustc", "rustc", 50.0, 300_000_000, "rustc --crate-name a"),
        MockProcess(203, 1, "rustc", "rustc", 40.0, 300_000_000, "rustc --crate-name b"),
        MockProcess(300, 1, "gopls", "gopls", 1.0, 400_000_000, "gopls -remote=auto"),
        MockProcess(301, 1, "gopls", "gopls", 1.0, 400_000_000, "gopls serve -listen=unix;/tmp/gopls"),
        MockProcess(302, 1, "go", "go", 30.0, 100_000_000, "go build ./..."),
    ]
    groups = group_processes(processes, RAM, _minimal_config(), None)
    names = {g.name: g.proc_count for g in groups if g.category == "tool"}
    assert names.get("Rust server") == 2
    assert names.get("Rust (2 procs)") == 2
    assert names.get("Go server") == 2
    assert names.get("Go") == 1


# ── macOS: root daemons, app helpers, Xcode toolchain ───────────────────


def _row_of(groups: list) -> dict[int, tuple[str, str]]:
    return {p.pid: (g.name, g.category) for g in groups for p in (g.processes or [])}


def test_empty_cmdline_with_exe_path_is_not_kernel() -> None:
    """macOS root daemons have an empty cmdline for non-root readers but a known
    exe path: they go to their system category / app rule, not Kernel. Kernel
    threads (no cmdline, no exe path) stay Kernel."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(0, 0, "kernel_task", "kernel_task", 1.0, 0, ""),
        MockProcess(10, 2, "kworker/0:0", "", 0.1, 0, ""),
        MockProcess(150, 1, "WindowServer", "WindowServer", 5.0, 100_000_000, "",
                    exe_path="/System/Library/PrivateFrameworks/SkyLight.framework/Versions/A/Resources/WindowServer"),
        MockProcess(151, 1, "com.macpaw.Clean", "com.macpaw.CleanMyMac5.Agent", 0.0, 20_000_000, "",
                    exe_path="/Library/PrivilegedHelperTools/com.macpaw.CleanMyMac5.Agent"),
        MockProcess(152, 1, "ArqAgent", "ArqAgent", 0.0, 20_000_000, "",
                    exe_path="/Applications/Arq.app/Contents/Resources/ArqAgent.app/Contents/MacOS/ArqAgent"),
    ]
    groups = group_processes(processes, RAM, _minimal_config(), None)
    row = _row_of(groups)
    assert row[0] == ("Kernel", "system")
    assert row[10] == ("Kernel", "system")
    assert row[150] == ("Display Server", "system")
    assert row[151] == ("CleanMyMac", "app")
    assert row[152] == ("Arq Backup", "app")


def test_cleanmymac_and_arq_helpers_join_app_row() -> None:
    """CleanMyMac's Finder extension and truncated-name menu agent, and Arq's main
    app, join the same row as the rest of the app."""
    from perf_glance.grouping.process_groups import group_processes

    cmm = "/Applications/CleanMyMac_5.app"
    processes = [
        MockProcess(200, 1, "CleanMyMac_5_HealthMonitor", "CleanMyMac_5_HealthMonitor", 0.0, 10_000_000,
                    "com.macpaw.CleanMyMac5.HealthMonitor",
                    exe_path=f"{cmm}/Contents/Library/LoginItems/CleanMyMac_5_HealthMonitor.app/Contents/MacOS/CleanMyMac_5_HealthMonitor"),
        MockProcess(201, 1, "CleanMyMac_5_FinderSyncExtension", "CleanMyMac_5_FinderSyncExtension", 0.0,
                    10_000_000, f"{cmm}/Contents/PlugIns/CleanMyMac_5_FinderSyncExtension.appex/Contents/MacOS/x",
                    exe_path=f"{cmm}/Contents/PlugIns/CleanMyMac_5_FinderSyncExtension.appex/Contents/MacOS/CleanMyMac_5_FinderSyncExtension"),
        # exe path unreadable: only the 16-char comm name survives
        MockProcess(202, 1, "CleanMyMac_5_Men", "CleanMyMac_5_Men", 0.0, 10_000_000,
                    "com.macpaw.CleanMyMac5.Menu"),
        MockProcess(203, 1, "Arq", "Arq", 0.0, 10_000_000, "/Applications/Arq.app/Contents/MacOS/Arq",
                    exe_path="/Applications/Arq.app/Contents/MacOS/Arq"),
        MockProcess(204, 1, "ArqMonitor", "ArqMonitor", 0.0, 10_000_000,
                    "/Applications/Arq.app/Contents/Resources/ArqMonitor.app/Contents/MacOS/ArqMonitor"),
        # Linux-shaped negative: an unrelated `arq` (e.g. a Python job queue CLI)
        MockProcess(205, 1, "arq", "arq", 0.0, 10_000_000, "/usr/bin/arq worker.WorkerSettings", uid=1000),
    ]
    groups = group_processes(processes, RAM, _minimal_config(), None)
    row = _row_of(groups)
    assert {row[p] for p in (200, 201, 202)} == {("CleanMyMac", "app")}
    assert row[203] == row[204] == ("Arq Backup", "app")
    assert row[205][0] != "Arq Backup"


def test_xcode_gnumake_and_ocamlrun_build() -> None:
    """macOS /usr/bin/make execs Xcode.app's gnumake; the bundle map would make it
    an "Xcode" app row. It goes to Make, and `ocamlrun ../ocamlopt` (OCaml
    bootstrap) resolves to ocamlopt -> OCaml."""
    from perf_glance.grouping.process_groups import group_processes

    gnumake = "/Applications/Xcode.app/Contents/Developer/usr/bin/gnumake"
    boot = "/Users/u/.opam/sw/.opam-switch/build/ocaml-variants.4.14.5/boot/ocamlrun"
    processes = [
        MockProcess(300, 1, "wezterm-gui", "wezterm-gui", 1.0, 100_000_000, "wezterm-gui"),
        MockProcess(301, 300, "zsh", "zsh", 0.0, 5_000_000, "-zsh"),
        MockProcess(302, 301, "gnumake", "gnumake", 0.0, 5_000_000,
                    "/Applications/Xcode.app/Contents/Developer/usr/bin/make -j7", exe_path=gnumake),
        MockProcess(303, 302, "gnumake", "gnumake", 0.0, 5_000_000,
                    "/Applications/Xcode.app/Contents/Developer/usr/bin/make -C lex allopt", exe_path=gnumake),
        MockProcess(304, 303, "ocamlrun", "ocamlrun", 99.0, 50_000_000,
                    "../boot/ocamlrun ../ocamlopt -nostdlib -I ../stdlib -c lexer.ml", exe_path=boot),
        MockProcess(305, 302, "ocamlrun", "ocamlrun", 99.0, 50_000_000,
                    "./boot/ocamlrun -I stdlib ./boot/ocamlc -c foo.ml", exe_path=boot),
        # ocamlrun running some other bytecode program is not the OCaml compiler
        MockProcess(306, 301, "ocamlrun", "ocamlrun", 0.0, 5_000_000, "ocamlrun ./mytool.byte --serve",
                    exe_path="/usr/local/bin/ocamlrun"),
    ]
    groups = group_processes(processes, RAM, _minimal_config(), {"gnumake": "Xcode"})
    row = _row_of(groups)
    assert row[303][0].startswith("Make") and row[303][1] == "tool"
    assert row[304][0].startswith("OCaml") and row[304][1] == "tool"
    assert row[305][0].startswith("OCaml") and row[305][1] == "tool"
    assert not row[306][0].startswith("OCaml")
    assert all(name != "Xcode" for name, _ in row.values())


def test_gmake_matches_make_tool() -> None:
    from perf_glance.grouping.process_groups import _match_tool, load_grouping_rules_cached

    tools = load_grouping_rules_cached().tools
    for exe in ("make", "gmake", "gnumake"):
        assert (_match_tool(exe, tools) or ("",))[0] == "Make"
    assert _match_tool("cmake", tools) is None or _match_tool("cmake", tools)[0] != "Make"


def test_xprotect_bundle_is_security_not_app() -> None:
    """XProtect.app processes would become an "XProtect" app row via the bundle
    map; they belong to macOS Security."""
    from perf_glance.grouping.process_groups import group_processes

    base = "/Library/Apple/System/Library/CoreServices/XProtect.app/Contents"
    processes = [
        MockProcess(400, 1, "XProtect", "XProtect", 0.0, 10_000_000, "", exe_path=f"{base}/MacOS/XProtect"),
        MockProcess(401, 1, "XprotectPluginService", "XprotectPluginService", 0.0, 10_000_000,
                    f"{base}/XPCServices/XprotectPluginService.xpc/Contents/MacOS/XprotectPluginService",
                    exe_path=f"{base}/XPCServices/XprotectPluginService.xpc/Contents/MacOS/XprotectPluginService"),
    ]
    exe_to_app = {"xprotect": "XProtect", "xprotectpluginservice": "XProtect"}
    groups = group_processes(processes, RAM, _minimal_config(), exe_to_app)
    row = _row_of(groups)
    assert row[400] == row[401] == ("macOS Security", "system")


def test_desktop_fallback_skips_tool_exes_linux() -> None:
    """Linux: .desktop apps still match by exe, and a tool exe that also has a
    .desktop entry stays a tool. Its non-tool children do not become that app."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(10, 1, "fooview", "fooview", 5.0, 200_000_000, "/usr/bin/fooview", uid=1000,
                    exe_path="/usr/bin/fooview"),
        MockProcess(11, 10, "foo-render", "foo-render", 0.5, 20_000_000,
                    "/usr/lib/fooview/foo-render --parent 10", uid=1000,
                    exe_path="/usr/lib/fooview/foo-render"),
        MockProcess(20, 1, "cmake", "cmake", 50.0, 500_000_000, "cmake --build build",
                    uid=1000, exe_path="/usr/bin/cmake"),
        MockProcess(21, 20, "foo-gen", "foo-gen", 0.0, 50_000_000, "/opt/foo/bin/foo-gen --out gen.c",
                    uid=1000, exe_path="/opt/foo/bin/foo-gen"),
    ]
    exe_to_app = {"fooview": "Foo Viewer", "cmake": "CMake GUI"}
    groups = group_processes(processes, RAM, _minimal_config(), exe_to_app)
    row = {p.pid: (g.name, g.category) for g in groups for p in (g.processes or [])}
    assert row[10] == row[11] == ("Foo Viewer", "app")
    assert row[21][0] != "CMake GUI"
    assert row[20][1] == "tool"


def test_smb_server_is_file_services() -> None:
    """SMB server daemons (Samba smbd on Linux; macOS File Sharing's smbd,
    rpcsvchost, digest-service as root with empty cmdline) are File Services."""
    from perf_glance.grouping.process_groups import group_processes

    processes = [
        MockProcess(500, 1, "smbd", "smbd", 0.0, 20_000_000, "/usr/sbin/smbd --foreground --no-process-group"),
        MockProcess(501, 1, "smbd", "smbd", 0.0, 10_000_000, "", exe_path="/usr/sbin/smbd"),
        MockProcess(502, 1, "rpcsvchost", "rpcsvchost", 0.0, 5_000_000, "", exe_path="/usr/libexec/rpcsvchost"),
        MockProcess(503, 1, "digest-service", "digest-service", 0.0, 5_000_000, "",
                    exe_path="/usr/libexec/digest-service"),
    ]
    groups = group_processes(processes, RAM, _minimal_config(), None)
    row = {p.pid: g.name for g in groups for p in (g.processes or [])}
    assert {row[p] for p in (500, 501, 502, 503)} == {"File Services"}


# ── Row users: app helpers run by system accounts, mixed-user labels ──────


def _uid_env(monkeypatch: pytest.MonkeyPatch) -> tuple[int, int]:
    """Pin the current uid to a login uid; return (me, other login user)."""
    from perf_glance.grouping import process_groups as pg

    me = pg._FIRST_HUMAN_UID + 7
    monkeypatch.setattr(pg.os, "getuid", lambda: me)
    return me, me + 1


def test_root_helper_folds_into_users_app_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """An app's root-owned helper joins the login user's row of that app; the
    row is labelled "<user>+" and the helper's sub-row shows root."""
    from perf_glance.grouping.process_groups import _uid_to_user, group_processes

    me, _ = _uid_env(monkeypatch)
    processes = [
        MockProcess(600, 1, "CleanMyMac_5_HealthMonitor", "CleanMyMac_5_HealthMonitor", 0.0, 10_000_000,
                    "com.macpaw.CleanMyMac5.HealthMonitor", uid=me),
        MockProcess(601, 1, "CleanMyMac_5_Men", "CleanMyMac_5_Men", 0.0, 10_000_000,
                    "com.macpaw.CleanMyMac5.Menu", uid=me),
        MockProcess(602, 1, "com.macpaw.Clean", "com.macpaw.CleanMyMac5.Agent", 0.0, 10_000_000, "",
                    uid=0, exe_path="/Library/PrivilegedHelperTools/com.macpaw.CleanMyMac5.Agent"),
        # root-only app: stays its own root row
        MockProcess(603, 1, "com.adobe.ARMDC.", "com.adobe.ARMDC.Communicator", 0.0, 10_000_000, "",
                    uid=0, exe_path="/Library/PrivilegedHelperTools/com.adobe.ARMDC.Communicator"),
    ]
    groups = group_processes(processes, RAM, _minimal_config(), None)
    cmm = [g for g in groups if g.name == "CleanMyMac"]
    assert len(cmm) == 1
    assert cmm[0].user == _uid_to_user(me) + "+"
    assert {p.pid for p in cmm[0].processes} == {600, 601, 602}
    sub_users = {c.name.split(" (")[0]: c.user for c in cmm[0].children}
    assert sub_users.get("com.macpaw.cleanmymac5.agent") == "root"
    adobe = [g for g in groups if g.name == "Adobe Creative Cloud"]
    assert len(adobe) == 1 and adobe[0].user == "root"


def test_root_helper_prefers_current_user_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two login users run the app: the helper goes to the current user's row;
    the other user's row stays theirs."""
    from perf_glance.grouping.process_groups import _uid_to_user, group_processes

    me, other = _uid_env(monkeypatch)
    processes = [
        MockProcess(610, 1, "ArqMonitor", "ArqMonitor", 0.0, 10_000_000, "/Applications/Arq.app/x", uid=me),
        MockProcess(611, 1, "ArqMonitor", "ArqMonitor", 0.0, 10_000_000, "/Applications/Arq.app/x", uid=other),
        MockProcess(612, 1, "ArqAgent", "ArqAgent", 0.0, 10_000_000, "", uid=0,
                    exe_path="/Applications/Arq.app/Contents/Resources/ArqAgent.app/Contents/MacOS/ArqAgent"),
    ]
    groups = group_processes(processes, RAM, _minimal_config(), None)
    arq = {g.user: {p.pid for p in g.processes} for g in groups if g.name == "Arq Backup"}
    assert arq == {_uid_to_user(me) + "+": {610, 612}, _uid_to_user(other): {611}}


def test_mixed_system_row_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    """The non-current-user system row is labelled by who is in it, not by its
    first process: root (+ service accounts) -> "root"; service accounts only ->
    "system"; root plus other people's session daemons -> "root+"."""
    from perf_glance.grouping import process_groups as pg

    me, other = _uid_env(monkeypatch)
    svc = pg._FIRST_HUMAN_UID - 260  # a service account (macOS _distnote-like / Linux daemon user)

    def label(procs: list) -> str:
        groups = pg.group_processes(procs, RAM, _minimal_config(), None)
        users = [g.user for g in groups if g.name == "macOS Services" and g.user != pg._uid_to_user(me)]
        assert len(users) == 1
        return users[0]

    def d(pid: int, uid: int) -> MockProcess:
        return MockProcess(pid, 1, "distnoted", "distnoted", 0.0, 1_000_000, "", uid=uid,
                           exe_path="/usr/sbin/distnoted")

    assert label([d(700, svc), d(701, 0)]) == "root"
    assert label([d(700, svc), d(701, svc + 1)]) == "system"
    assert label([d(700, svc), d(701, 0), d(702, other)]) == "root+"
    assert label([d(700, 0), d(701, other), d(702, other + 1)]) == "root+"
    assert label([d(700, 0)]) == "root"


# ── Server hosts: multiplexers, routing daemons, VMs ────────────────────

def _rows(processes: list[MockProcess]) -> dict[str, set[int]]:
    from perf_glance.grouping.process_groups import group_processes

    rows: dict[str, set[int]] = {}
    for g in group_processes(processes, RAM, _minimal_config(), None):
        rows.setdefault(g.name, set()).update(p.pid for p in g.processes)
    return rows


@pytest.mark.parametrize("mux", ["herdr", "rex"])
def test_multiplexer_does_not_claim_pane_processes(mux: str) -> None:
    """The multiplexer server has its own row; programs in its panes, under a
    shell or started directly, keep theirs."""
    rows = _rows([
        MockProcess(10, 1, mux, mux, 0.0, 80_000_000, f"/home/u/.local/bin/{mux} server"),
        MockProcess(11, 10, "bash", "bash", 0.0, 8_000_000, "-bash"),
        MockProcess(12, 11, "claude", "claude", 0.0, 300_000_000, "claude"),
        MockProcess(13, 10, "claude", "claude", 0.0, 300_000_000, "claude --resume x"),
        MockProcess(14, 11, "btop", "btop", 0.0, 40_000_000, "btop"),
    ])
    assert rows[mux] == {10}
    assert rows["Claude"] == {12, 13}
    assert rows["btop"] == {14}


def test_server_daemons_share_category_rows() -> None:
    rows = _rows([
        MockProcess(20, 1, "bgpd", "bgpd", 0.0, 12_000_000, "/usr/lib/frr/bgpd -d"),
        MockProcess(21, 1, "zebra", "zebra", 0.0, 12_000_000, "/usr/lib/frr/zebra -d"),
        MockProcess(22, 1, "Bgp-main", "Bgp-main", 0.0, 200_000_000, "Bgp"),
        MockProcess(23, 1, "Sysdb", "Sysdb", 0.0, 200_000_000, "Sysdb"),
        MockProcess(24, 1, "AgentMonitorWor", "AgentMonitorWorker-1", 0.0, 80_000_000, "AgentMonitorWorker-1"),
        MockProcess(25, 1, "qemu-system-x86", "qemu-system-x86_64", 0.0, 900_000_000, "qemu-system-x86_64 -enable-kvm"),
        MockProcess(26, 1, "containerd-shim", "containerd-shim-runc-v2", 0.0, 10_000_000, "containerd-shim-runc-v2 -id a"),
    ])
    assert rows["FRR Routing"] == {20, 21}
    assert rows["Arista EOS"] == {22, 23, 24}
    assert rows["Virtualization"] == {25, 26}


@pytest.mark.parametrize("exe, cmdline", [
    ("bazel(myws)", "bazel(myws) --add-opens=java.base/java.lang=ALL-UNNAMED"),
    ("bazelisk", "bazelisk build //..."),
])
def test_bazel_server_and_wrappers_are_bazel(exe: str, cmdline: str) -> None:
    rows = _rows([MockProcess(30, 1, exe, exe, 0.0, 900_000_000, cmdline)])
    assert rows["Bazel"] == {30}


def test_other_users_login_shell_is_a_shell() -> None:
    rows = _rows([
        MockProcess(40, 1, "bash", "-bash", 0.0, 8_000_000, "-bash"),
        MockProcess(41, 40, "btop", "btop", 0.0, 40_000_000, "btop"),
    ])
    assert rows["Shells"] == {40}
    assert rows["btop"] == {41}


def test_program_run_through_the_dynamic_loader() -> None:
    rows = _rows([MockProcess(
        42, 1, "ld-linux-x86-64", "ld-linux-x86-64.so.2", 0.0, 40_000_000,
        "/lib64/ld-linux-x86-64.so.2 /usr/sbin/rsyslogd -n",
    )])
    assert rows["Logging / Monitoring"] == {42}


@pytest.mark.parametrize("cmdline, label", [
    ("java -jar app.jar", "app"),
    ("java -Xmx2g -jar /opt/x/Tool-1.2.3.JAR --port 80", "tool-1.2.3"),
    ("java -cp /opt/x/lib.jar com.example.Main", "main"),
])
def test_java_label_is_jar_or_class_name(cmdline: str, label: str) -> None:
    from perf_glance.grouping.process_groups import proc_label

    assert proc_label(MockProcess(50, 1, "java", "java", 0.0, 0, cmdline)) == label


def test_bazel_server_with_readable_exe() -> None:
    """Your own Bazel server's exe resolves to java; it runs A-server.jar."""
    rows = _rows([MockProcess(
        51, 1, "java", "java", 0.0, 900_000_000,
        "bazel(myws) -Xmx2g -jar /home/u/.cache/bazel/install/x/A-server.jar",
    )])
    assert rows["Bazel"] == {51}


@pytest.mark.parametrize("category, exes", [
    ("Web / Proxy", ["nginx", "haproxy", "squid", "pinger", "log_file_daemon", "apache2", "httpd"]),
    ("Network", ["lldpd", "snmpd", "dropbear"]),
    ("Logging / Monitoring", ["syslogd"]),
    ("Security / Auth", ["fail2ban-server"]),
    ("Virtualization", ["docker-proxy", "virtqemud", "virtiofsd"]),
    ("Arista EOS", ["inotifyrun", "FileClock", "core_annotate_util", "SharedSecretProfile"]),
])
def test_server_daemon_category(category: str, exes: list[str]) -> None:
    processes = [
        MockProcess(60 + i, 1, exe, exe, 0.0, 10_000_000, exe) for i, exe in enumerate(exes)
    ]
    assert _rows(processes)[category] == {p.pid for p in processes}


def test_apple_extensions_are_not_apps_of_their_own() -> None:
    """Extensions inside .appex bundles join a macOS category instead of each
    making a row named after its bundle; the app itself stays an app."""
    from perf_glance.grouping.process_groups import group_processes

    exes = ["RemindersIntentsExtension", "WeatherIntents", "PowerChime", "Siri AI"]
    processes = [MockProcess(70 + i, 1, e, e, 0.0, 1_000_000, e) for i, e in enumerate(exes)]
    processes.append(MockProcess(80, 1, "Reminders", "Reminders", 0.0, 90_000_000, "Reminders"))
    bundle_names = {e.lower(): e for e in exes} | {"reminders": "Reminders"}
    groups = group_processes(processes, RAM, _minimal_config(), bundle_names)
    rows = {g.name: {p.pid for p in g.processes} for g in groups}
    assert rows == {"macOS Desktop": {70, 71, 72}, "macOS Siri & AI": {73}, "Reminders": {80}}


def test_adobe_helpers_and_sshd_helpers() -> None:
    rows = _rows([
        MockProcess(81, 1, "Adobe Crash Processor", "Adobe Crash Processor", 0.0, 1_000_000, "x"),
        MockProcess(82, 1, "ACCFinderSync", "ACCFinderSync", 0.0, 1_000_000, "x"),
        MockProcess(83, 1, "sshd-session", "sshd-session", 0.0, 1_000_000, "sshd-session: u"),
    ])
    assert rows["Adobe Creative Cloud"] == {81, 82}
    assert rows["Network"] == {83}


@pytest.mark.parametrize("exe, cmdline, label", [
    ("python3", "python3 -c import os; os.getcwd()", "python3"),
    ("python3.12", "/u/tools/bin/python -c from x import y", "python3.12"),
    ("python3.14", "python3 -c import os", "python3.14"),
    ("python3.14", "python3.14 -c import os", "python3.14"),
    ("node", "node -e console.log(1)", "node"),
    ("node", "/usr/bin/node --print process.version", "node"),
    ("perl", "perl -ne print", "perl"),
    ("ruby", "ruby -e sleep", "ruby"),
    ("python3", "python3 /opt/x/job.py -c conf.toml", "job.py"),
    ("python3", "python3 -m http.server", "http.server"),
])
def test_inline_code_is_not_a_program_name(exe: str, cmdline: str, label: str) -> None:
    """`python -c "import x"` is python, not a program called "import"."""
    from perf_glance.grouping.process_groups import proc_label

    assert proc_label(MockProcess(90, 1, exe, exe, 0.0, 0, cmdline)) == label
