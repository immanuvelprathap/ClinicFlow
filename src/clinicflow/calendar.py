"""Multi-day calendar arithmetic.

A clinic calendar is a grid of `weeks * 5` weekdays, each split into
`slots_per_day` 30-minute slots starting at `start_hour`. Every (day, time)
pair gets one integer slot id, so the rest of the model (domains, binary
"no double booking" constraints) does not change at all:

    slot_id = day_index * slots_per_day + slot_of_day

`day_index` counts weekdays from `start_date`. This module only converts
between slot ids and human-readable dates/times and validates instances.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

WEEKDAY = ["Mon", "Tue", "Wed", "Thu", "Fri"]
MONTH = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@dataclass(frozen=True)
class Calendar:
    start_date: str  # ISO date of day 0, should be a Monday
    weeks: int
    slots_per_day: int
    start_hour: int = 8

    @property
    def days(self) -> int:
        return self.weeks * 5

    @property
    def total_slots(self) -> int:
        return self.days * self.slots_per_day

    def valid(self, slot: int) -> bool:
        return 0 <= slot < self.total_slots

    def day_of(self, slot: int) -> int:
        return slot // self.slots_per_day

    def slot_of_day(self, slot: int) -> int:
        return slot % self.slots_per_day

    def date_of(self, slot: int) -> date:
        day = self.day_of(slot)
        return date.fromisoformat(self.start_date) + timedelta(days=(day // 5) * 7 + day % 5)

    def time_label(self, slot: int) -> str:
        minutes = self.start_hour * 60 + self.slot_of_day(slot) * 30
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    def label(self, slot: int) -> str:
        d = self.date_of(slot)
        return f"{WEEKDAY[d.weekday()]} {d.day} {MONTH[d.month - 1]} {self.time_label(slot)}"

    def labels(self, upto: int | None = None) -> dict[int, str]:
        n = self.total_slots if upto is None else upto
        return {s: self.label(s) for s in range(n)}

    def slot_for(self, day: int, time_of_day: int) -> int:
        """Slot id from a weekday index and slot-of-day index."""
        return day * self.slots_per_day + time_of_day

    def slots_on_days(self, days: list[int], times: list[int] | None = None) -> list[int]:
        out = []
        for d in days:
            for t in (times if times is not None else range(self.slots_per_day)):
                s = self.slot_for(d, t)
                if self.valid(s):
                    out.append(s)
        return out


def make_calendar(data: dict | None) -> Calendar | None:
    if not data:
        return None
    weeks = int(data["weeks"])
    slots_per_day = int(data["slots_per_day"])
    # Dimension caps: uploaded JSON is untrusted input, and the loader expands
    # slots x labels eagerly -- without bounds a small file could exhaust memory.
    if not 1 <= weeks <= 104:
        raise ValueError(f"calendar weeks {weeks} outside sane range 1-104")
    if not 1 <= slots_per_day <= 48:
        raise ValueError(f"calendar slots_per_day {slots_per_day} outside sane range 1-48")
    return Calendar(
        start_date=data["start_date"],
        weeks=weeks,
        slots_per_day=slots_per_day,
        start_hour=int(data.get("start_hour", 8)),
    )
