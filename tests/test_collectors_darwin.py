"""Tests for macOS (Darwin) collector implementations via psutil mocking."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def test_darwin_cpu_uses_psutil(monkeypatch: "pytest.MonkeyPatch") -> None:
    """darwin/cpu.py read_cpu() uses psutil.cpu_times and cpu_freq."""
    import pytest
    from perf_glance.collectors.darwin import cpu as darwin_cpu

    # Fake per-core times: 2 cores, each with user+system+idle summing to 100
    core_times = [
        SimpleNamespace(user=20.0, system=10.0, idle=70.0, nice=0.0),
        SimpleNamespace(user=30.0, system=5.0, idle=65.0, nice=0.0),
    ]
    # sum() on a SimpleNamespace won't work; patch __iter__ instead via namedtuple-like object
    import collections
    CoreTimes = collections.namedtuple("CoreTimes", ["user", "system", "idle", "nice"])
    core_times = [CoreTimes(20.0, 10.0, 70.0, 0.0), CoreTimes(30.0, 5.0, 65.0, 0.0)]

    freq = SimpleNamespace(current=2400.0)

    monkeypatch.setattr(darwin_cpu.psutil, "cpu_times", lambda percpu=False: core_times)
    def fake_cpu_freq(percpu: bool = False):
        if percpu:
            return [freq, freq]
        return freq

    monkeypatch.setattr(darwin_cpu.psutil, "cpu_freq", fake_cpu_freq)

    snap1 = darwin_cpu.read_cpu(None)
    assert len(snap1.per_core_pct) == 2
    assert snap1.aggregate_pct == 0.0
    assert snap1.frequency_ghz == pytest.approx(2.4)
    assert snap1._raw_times is not None

    # Second read with shifted times → non-zero %
    core_times2 = [CoreTimes(25.0, 12.0, 73.0, 0.0), CoreTimes(35.0, 6.0, 69.0, 0.0)]
    monkeypatch.setattr(darwin_cpu.psutil, "cpu_times", lambda percpu=False: core_times2)

    snap2 = darwin_cpu.read_cpu(snap1)
    assert snap2.per_core_freq_ghz == pytest.approx([2.4, 2.4])
    assert len(snap2.per_core_pct) == 2
    assert all(0.0 <= p <= 100.0 for p in snap2.per_core_pct)


def test_darwin_memory_uses_psutil(monkeypatch: "pytest.MonkeyPatch") -> None:
    """darwin/memory.py read_memory() uses psutil.virtual_memory and swap_memory."""
    from perf_glance.collectors.darwin import memory as darwin_mem

    vm = SimpleNamespace(total=16 * 1024**3, used=8 * 1024**3, inactive=2 * 1024**3, percent=50.0)
    sw = SimpleNamespace(total=4 * 1024**3, used=1 * 1024**3, percent=25.0)

    monkeypatch.setattr(darwin_mem.psutil, "virtual_memory", lambda: vm)
    monkeypatch.setattr(darwin_mem.psutil, "swap_memory", lambda: sw)

    snap = darwin_mem.read_memory()
    assert snap.ram_total_bytes == 16 * 1024**3
    assert snap.ram_used_bytes == 8 * 1024**3
    assert snap.ram_cached_bytes == 2 * 1024**3
    assert snap.ram_percent == 50.0
    assert snap.swap_total_bytes == 4 * 1024**3
    assert snap.swap_used_bytes == 1 * 1024**3
    assert snap.has_swap is True


def test_darwin_processes_uses_psutil(monkeypatch: "pytest.MonkeyPatch") -> None:
    """darwin/processes.py read_processes() uses psutil.pids and psutil.Process."""
    import psutil
    from perf_glance.collectors.darwin import processes as darwin_proc

    monkeypatch.setattr(darwin_proc, "_list_pids", lambda: [42])

    mock_proc = MagicMock()
    mock_proc.__enter__ = lambda s: s
    mock_proc.__exit__ = MagicMock(return_value=False)
    mock_proc.name.return_value = "bash"
    mock_proc.ppid.return_value = 1
    mock_proc.exe.return_value = "/bin/bash"
    mock_proc.cmdline.return_value = ["/bin/bash", "-l"]
    mock_proc.uids.return_value = SimpleNamespace(real=501)
    mock_proc.memory_info.return_value = SimpleNamespace(rss=4096 * 10)
    mock_proc.cpu_times.return_value = SimpleNamespace(user=0.5, system=0.1)
    mock_proc.create_time.return_value = 1700000000.0
    mock_proc.oneshot.return_value = mock_proc

    def fake_process(pid: int) -> MagicMock:
        return mock_proc

    monkeypatch.setattr(darwin_proc.psutil, "Process", fake_process)

    procs, per_pid = darwin_proc.read_processes(100.0, 160.0, {42: (50, 50)})
    assert len(procs) == 1
    p = procs[0]
    assert p.pid == 42
    assert p.name == "bash"
    assert p.exe == "bash"
    assert p.uid == 501
    assert p.rss_bytes == 4096 * 10
    assert p.starttime_ticks == int(1700000000.0 * 100)
    assert 42 in per_pid


def test_darwin_process_cpu_pct_is_share_of_machine(monkeypatch: "pytest.MonkeyPatch") -> None:
    """One process busy on one of 8 cores for 1 s is 12.5% of the machine.

    get_aggregate_cpu_times() and per-process times must share a unit (1/100 s);
    a mismatch made every macOS process ~100x too high and capped at 100.
    """
    from perf_glance.collectors.darwin import processes as darwin_proc

    clock = {"t": 1000.0}
    busy = {"cpu": 10.0}
    monkeypatch.setattr(darwin_proc.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(darwin_proc.psutil, "cpu_count", lambda: 8)
    monkeypatch.setattr(darwin_proc, "_list_pids", lambda: [42])

    def fake_process(pid: int) -> MagicMock:
        m = MagicMock()
        m.oneshot.return_value = m
        m.__enter__ = lambda s: s
        m.__exit__ = MagicMock(return_value=False)
        m.name.return_value = "worker"
        m.ppid.return_value = 1
        m.exe.return_value = "/usr/bin/worker"
        m.cmdline.return_value = ["worker"]
        m.uids.return_value = SimpleNamespace(real=501)
        m.memory_info.return_value = SimpleNamespace(rss=0)
        m.cpu_times.return_value = SimpleNamespace(user=busy["cpu"], system=0.0)
        m.create_time.return_value = 0.0
        return m

    monkeypatch.setattr(darwin_proc.psutil, "Process", fake_process)

    t0 = darwin_proc.get_aggregate_cpu_times()
    _, prev = darwin_proc.read_processes(0.0, t0, None)
    clock["t"] += 1.0
    busy["cpu"] += 1.0
    t1 = darwin_proc.get_aggregate_cpu_times()
    procs, _ = darwin_proc.read_processes(t0, t1, prev)
    assert abs(procs[0].cpu_pct - 12.5) < 1e-9


def test_darwin_cpu_single_frequency_is_not_per_core(monkeypatch: "pytest.MonkeyPatch") -> None:
    """One machine-wide frequency must not be shown against the first core."""
    import collections

    from perf_glance.collectors.darwin import cpu as darwin_cpu

    CoreTimes = collections.namedtuple("CoreTimes", ["user", "system", "idle", "nice"])
    freq = SimpleNamespace(current=3204.0)
    monkeypatch.setattr(
        darwin_cpu.psutil, "cpu_times", lambda percpu=False: [CoreTimes(1.0, 1.0, 1.0, 0.0)] * 2
    )
    monkeypatch.setattr(
        darwin_cpu.psutil, "cpu_freq", lambda percpu=False: [freq] if percpu else freq
    )

    assert darwin_cpu.read_cpu(None).per_core_freq_ghz is None


def test_darwin_processes_denied_by_psutil_are_read_from_ps(
    monkeypatch: "pytest.MonkeyPatch",
) -> None:
    """Other users' processes deny memory_info/cpu_times; ps supplies both."""
    import psutil
    from perf_glance.collectors.darwin import processes as darwin_proc

    def fake_process(pid: int) -> MagicMock:
        m = MagicMock()
        m.oneshot.return_value = m
        m.__enter__ = lambda s: s
        m.__exit__ = MagicMock(return_value=False)
        m.name.return_value = "logd"
        m.ppid.return_value = 1
        m.exe.return_value = "/usr/libexec/logd"
        m.cmdline.side_effect = psutil.AccessDenied(pid)
        m.uids.return_value = SimpleNamespace(real=0)
        m.memory_info.side_effect = psutil.AccessDenied(pid)
        m.cpu_times.side_effect = psutil.AccessDenied(pid)
        m.create_time.return_value = 0.0
        return m

    ps_calls = []

    def fake_run(args: list[str], **kwargs: object) -> SimpleNamespace:
        ps_calls.append(args)
        return SimpleNamespace(stdout="    7  18672  66:36.42\n    8   1024   0:00.50\n")

    monkeypatch.setattr(darwin_proc, "_list_pids", lambda: [7, 8, 9])
    monkeypatch.setattr(darwin_proc.psutil, "Process", fake_process)
    monkeypatch.setattr(darwin_proc.subprocess, "run", fake_run)

    ticks = 66 * 60 * 100 + 3642
    procs, per_pid = darwin_proc.read_processes(0.0, 1000.0, {7: (ticks - 100, 0), 9: (5, 5)})

    assert len(ps_calls) == 1
    by_pid = {p.pid: p for p in procs}
    assert by_pid[7].rss_bytes == 18672 * 1024
    assert by_pid[7].cpu_pct == 10.0
    assert per_pid[7][0] == ticks
    # Unknown to ps as well: shown as zero, and no baseline to spike from
    assert by_pid[9].rss_bytes == 0
    assert by_pid[9].cpu_pct == 0.0
    assert 9 not in per_pid
