"""CPU core kinds (fast/slow) on Linux, read from sysfs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# A CPU starts a slower tier when its rating falls below this share of the
# fastest CPU of the tier above. "Favoured" cores of one kind differ by a few
# percent; real core kinds (Zen 5c, ARM LITTLE) by 25% or more.
_TIER_RATIO = 0.8


@dataclass(frozen=True)
class CoreKind:
    """CPUs of one kind. `cpus` index into CPUSnapshot.per_core_pct."""

    label: str  # "P" (performance), "E" (efficiency) or "C" (neither)
    cpus: tuple[int, ...]


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def _parse_cpu_list(text: str | None) -> list[int]:
    """Parse the kernel's CPU list format, e.g. "0-3,12-15"."""
    cpus: list[int] = []
    for part in (text or "").split(","):
        first, _, last = part.partition("-")
        try:
            cpus.extend(range(int(first), int(last or first) + 1))
        except ValueError:
            pass
    return cpus


def _tiers(ratings: dict[int, int]) -> list[list[int]]:
    """Group CPUs into tiers of similar rating, fastest first."""
    tiers: list[list[int]] = []
    top = 0
    for cpu, rating in sorted(ratings.items(), key=lambda item: -item[1]):
        if rating < top * _TIER_RATIO or not tiers:
            tiers.append([])
            top = rating
        tiers[-1].append(cpu)
    return [sorted(tier) for tier in tiers]


def read_core_kinds(sys_devices: Path = Path("/sys/devices")) -> tuple[CoreKind, ...]:
    """Return core kinds, fastest first; empty if all cores are alike or unknown.

    Tries, in order: the Intel hybrid PMU lists, the scheduler's cpu_capacity
    (ARM) and the maximum frequency (AMD, which has neither of the former).
    """
    cpu_root = sys_devices / "system" / "cpu"
    # psutil lists online CPUs only, so positions and CPU numbers can differ.
    online = _parse_cpu_list(_read(cpu_root / "online"))
    position = {cpu: i for i, cpu in enumerate(online)}

    def kinds(labelled: list[tuple[str, list[int]]]) -> tuple[CoreKind, ...]:
        return tuple(
            CoreKind(label, tuple(position[c] for c in cpus if c in position))
            for label, cpus in labelled
        )

    intel = [
        (label, _parse_cpu_list(_read(sys_devices / pmu / "cpus")))
        for label, pmu in (("P", "cpu_core"), ("E", "cpu_atom"))
    ]
    if all(cpus for _, cpus in intel):
        return kinds(intel)

    for rating_file in ("cpu_capacity", "cpufreq/cpuinfo_max_freq"):
        ratings: dict[int, int] = {}
        for cpu in online:
            text = _read(cpu_root / f"cpu{cpu}" / rating_file)
            if text is None or not text.isdigit():
                break
            ratings[cpu] = int(text)
        else:
            tiers = _tiers(ratings)
            if len(tiers) > 1:
                middle = sorted(c for tier in tiers[1:-1] for c in tier)
                mid = [("C", middle)] if middle else []
                return kinds([("P", tiers[0]), *mid, ("E", tiers[-1])])
    return ()
