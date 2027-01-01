"""Tests for core-kind detection and its display."""

from __future__ import annotations

from pathlib import Path

from perf_glance.collectors.cpu import CPUSnapshot
from perf_glance.collectors.darwin.topology import parse_ioreg
from perf_glance.collectors.linux.topology import CoreKind, read_core_kinds
from perf_glance.config import ThemeConfig
from perf_glance.widgets.cpu_section import CPUSection


def _sysfs(root: Path, files: dict[str, object]) -> Path:
    for name, value in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{value}\n")
    return root


def _per_cpu(name: str, values: list[int]) -> dict[str, object]:
    return {f"system/cpu/cpu{i}/{name}": v for i, v in enumerate(values)}


def test_intel_hybrid(tmp_path: Path) -> None:
    root = _sysfs(tmp_path, {
        "system/cpu/online": "0-5",
        "cpu_core/cpus": "0-3",
        "cpu_atom/cpus": "4-5",
    })
    assert read_core_kinds(root) == (CoreKind("P", (0, 1, 2, 3)), CoreKind("E", (4, 5)))


def test_offline_cpus_shift_positions(tmp_path: Path) -> None:
    root = _sysfs(tmp_path, {
        "system/cpu/online": "0,2,4-5",
        "cpu_core/cpus": "0-3",
        "cpu_atom/cpus": "4-5",
    })
    assert read_core_kinds(root) == (CoreKind("P", (0, 1)), CoreKind("E", (2, 3)))


def test_max_frequency_when_capacity_is_uniform(tmp_path: Path) -> None:
    root = _sysfs(tmp_path, {
        "system/cpu/online": "0-3",
        **_per_cpu("cpu_capacity", [1024] * 4),
        **_per_cpu("cpufreq/cpuinfo_max_freq", [3289474, 5157895, 5157895, 3289474]),
    })
    assert read_core_kinds(root) == (CoreKind("P", (1, 2)), CoreKind("E", (0, 3)))


def test_three_capacity_tiers(tmp_path: Path) -> None:
    root = _sysfs(tmp_path, {
        "system/cpu/online": "0-2",
        **_per_cpu("cpu_capacity", [250, 700, 1024]),
    })
    assert read_core_kinds(root) == (
        CoreKind("P", (2,)), CoreKind("C", (1,)), CoreKind("E", (0,)),
    )


def test_favoured_cores_are_one_kind(tmp_path: Path) -> None:
    root = _sysfs(tmp_path, {
        "system/cpu/online": "0-1",
        **_per_cpu("cpufreq/cpuinfo_max_freq", [5200000, 5000000]),
    })
    assert read_core_kinds(root) == ()


def test_no_information(tmp_path: Path) -> None:
    assert read_core_kinds(tmp_path) == ()


def test_parse_ioreg() -> None:
    nodes = "".join(
        f'  +-o cpu{i}@{i}  <class IOPlatformDevice>\n'
        f'  |     "logical-cpu-id" = {i}\n'
        f'  |     "cluster-type" = <"{"E" if i < 2 else "P"}">\n'
        for i in range(4)
    )
    text = "+-o cpus  <class IOPlatformDevice>\n" + nodes
    assert parse_ioreg(text) == (CoreKind("P", (2, 3)), CoreKind("E", (0, 1)))
    assert parse_ioreg("+-o cpus  <class IOPlatformDevice>\n") == ()
    assert parse_ioreg(text.replace('<"E">', '<"S">')) == ()
    third = '  +-o cpu4@4\n  |     "logical-cpu-id" = 4\n  |     "cluster-type" = <"M">\n'
    assert parse_ioreg(text + third) == (
        CoreKind("P", (2, 3)), CoreKind("C", (4,)), CoreKind("E", (0, 1)),
    )


def _render(kinds: tuple[CoreKind, ...]) -> str:
    widget = CPUSection(core_kinds=kinds)
    shown: list[object] = []
    widget.update = shown.append  # type: ignore[method-assign]
    snapshot = CPUSnapshot(per_core_pct=[0.0] * 4, aggregate_pct=0.0, frequency_ghz=None)
    widget.update_cpu(snapshot, None, ThemeConfig(), show_freq=False, show_temp=False)
    return str(shown[-1])


def test_display_lists_fast_cores_first() -> None:
    lines = _render((CoreKind("P", (2, 3)), CoreKind("E", (0, 1)))).splitlines()
    assert lines[0].endswith("2P+2E")
    assert lines[1].index("P2 ") < lines[1].index("E0 ")
    assert lines[2].index("P3 ") < lines[2].index("E1 ")


def test_display_ignores_unknown_or_stale_kinds() -> None:
    for kinds in ((), (CoreKind("P", (0,)), CoreKind("E", (1,)))):
        out = _render(kinds)
        assert "C0 " in out and "C3 " in out and "P" not in out.splitlines()[1]
