"""CPU core kinds (performance/efficiency) on macOS, read with ioreg."""

from __future__ import annotations

import re
import subprocess

from perf_glance.collectors.linux.topology import CoreKind

_CPU_ID_RE = re.compile(r'"logical-cpu-id" = (\d+)')
_CLUSTER_RE = re.compile(r'"cluster-type" = <"(\w)')


def parse_ioreg(text: str) -> tuple[CoreKind, ...]:
    """Parse `ioreg -r -n cpus` output into core kinds, fastest first."""
    clusters: dict[str, list[int]] = {}
    for node in text.split("+-o cpu"):
        cpu = _CPU_ID_RE.search(node)
        cluster = _CLUSTER_RE.search(node)
        if cpu and cluster:
            clusters.setdefault(cluster[1], []).append(int(cpu[1]))
    # Without both of these there is no telling fast from slow.
    if not {"P", "E"} <= set(clusters):
        return ()
    other = [c for label, cpus in clusters.items() if label not in "PE" for c in cpus]
    labelled = [("P", clusters["P"]), ("C", other), ("E", clusters["E"])]
    return tuple(CoreKind(label, tuple(sorted(cpus))) for label, cpus in labelled if cpus)


def read_core_kinds() -> tuple[CoreKind, ...]:
    """Return core kinds, fastest first; empty on Intel Macs or on failure."""
    try:
        result = subprocess.run(
            ["/usr/sbin/ioreg", "-p", "IODeviceTree", "-r", "-n", "cpus", "-l"],
            capture_output=True, text=True, timeout=5, check=True,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return ()
    return parse_ioreg(result.stdout)
