"""Process list collector — macOS (psutil)."""

from __future__ import annotations

import re
import subprocess
import time

import psutil

from perf_glance.collectors.linux.processes import ProcessInfo

_VERSION_EXE_RE = re.compile(r"^\d+(\.\d+)+$")


def _effective_exe(raw_exe: str) -> str:
    """Return a clean exe name from a full path, applying version-number stripping."""
    if not raw_exe:
        return ""
    from pathlib import Path
    p = Path(raw_exe)
    name = p.name
    if _VERSION_EXE_RE.match(name):
        grandparent = p.parent.parent.name
        if grandparent and not _VERSION_EXE_RE.match(grandparent):
            return grandparent
    return name


def _list_pids() -> list[int]:
    return psutil.pids()


def _parse_cpu_time(text: str) -> int:
    """Convert a ps TIME value ("66:36.42", minutes:seconds) to 1/100 s ticks."""
    seconds = 0.0
    for part in text.split(":"):
        seconds = seconds * 60 + float(part)
    return round(seconds * 100)


def _read_ps_usage() -> dict[int, tuple[int, int]]:
    """Return {pid: (rss_bytes, cpu_ticks)} for every process, as reported by ps.

    macOS lets psutil read memory and CPU time only for the caller's own
    processes. /bin/ps is setuid root, so it can report them for all.
    """
    try:
        out = subprocess.run(
            ["/bin/ps", "-axo", "pid=,rss=,time="],
            capture_output=True, text=True, check=True, timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}

    usage: dict[int, tuple[int, int]] = {}
    for line in out.splitlines():
        try:
            pid, rss_kib, cpu_time = line.split()
            usage[int(pid)] = (int(rss_kib) * 1024, _parse_cpu_time(cpu_time))
        except ValueError:
            continue
    return usage


def read_processes(
    previous_cpu_total: float,
    current_cpu_total: float,
    previous_per_pid: dict[int, tuple[int, int]] | None,
) -> tuple[list[ProcessInfo], dict[int, tuple[int, int]]]:
    """Read process list with CPU% via psutil."""
    pids = _list_pids()
    current_per_pid: dict[int, tuple[int, int]] = {}
    processes: list[ProcessInfo] = []

    cpu_delta = current_cpu_total - previous_cpu_total
    # Filled on the first process psutil is not allowed to inspect
    ps_usage: dict[int, tuple[int, int]] | None = None

    for pid in pids:
        try:
            proc = psutil.Process(pid)
            with proc.oneshot():
                name = proc.name()
                ppid = proc.ppid()
                try:
                    raw_exe = proc.exe()
                except (psutil.AccessDenied, OSError):
                    raw_exe = ""
                try:
                    cmdline_list = proc.cmdline()
                    cmdline = " ".join(cmdline_list)
                except (psutil.AccessDenied, OSError):
                    cmdline = ""
                try:
                    uid = proc.uids().real
                except (psutil.AccessDenied, AttributeError):
                    uid = 0
                try:
                    mem = proc.memory_info()
                    rss_bytes = mem.rss
                except (psutil.AccessDenied, OSError):
                    rss_bytes = None
                try:
                    cpu_times = proc.cpu_times()
                    total_time = int((cpu_times.user + cpu_times.system) * 100)
                except (psutil.AccessDenied, OSError):
                    total_time = None
                try:
                    starttime_ticks = int(proc.create_time() * 100)
                except (psutil.AccessDenied, OSError):
                    starttime_ticks = 0
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue

        exe = _effective_exe(raw_exe) or name
        if "/" in exe:
            exe = exe.split("/")[-1]

        if rss_bytes is None or total_time is None:
            if ps_usage is None:
                ps_usage = _read_ps_usage()
            ps_rss, ps_time = ps_usage.get(pid, (None, None))
            rss_bytes = ps_rss if rss_bytes is None else rss_bytes
            total_time = ps_time if total_time is None else total_time
        rss_bytes = rss_bytes or 0

        # An unknown time is not recorded: a stored 0 would turn the next
        # successful reading into a 100% spike.
        if total_time is not None:
            current_per_pid[pid] = (total_time, total_time)

        cpu_pct = 0.0
        if total_time is not None and previous_per_pid and pid in previous_per_pid and cpu_delta > 0:
            prev_total = previous_per_pid[pid][0]
            process_delta = total_time - prev_total
            cpu_pct = 100.0 * process_delta / cpu_delta
            cpu_pct = min(100.0, max(0.0, cpu_pct))

        processes.append(
            ProcessInfo(
                pid=pid,
                ppid=ppid,
                name=name,
                exe=exe,
                cpu_pct=cpu_pct,
                rss_bytes=rss_bytes,
                cmdline=cmdline,
                uid=uid,
                starttime_ticks=starttime_ticks,
                exe_path=raw_exe,
            )
        )

    return processes, current_per_pid


def get_aggregate_cpu_times() -> float:
    """Return total CPU time across all cores in 1/100 s ticks (analogous to Linux ticks sum).

    Must use the same unit as the per-process times in read_processes()
    (CPU-seconds * 100), so cpu_pct is the share of the whole machine.
    """
    cpu_count = psutil.cpu_count() or 1
    return time.monotonic() * cpu_count * 100
