"""Synthetic 3-month clinic calendars (seeded, reproducible).

Builds a calendar the way a real one comes about: patient requests arrive one
at a time and are placed incrementally into whatever is still free, so the
result is a realistic partially-booked calendar at a chosen fill rate.
"""

from __future__ import annotations

import random

from clinicflow.bookings import CalendarInstance, FixedBooking, _options_for
from clinicflow.calendar import Calendar
from clinicflow.models import Appointment, Doctor, Instance, Room

SPECIALTIES = ["general", "cardiology", "dermatology", "orthopedics", "pediatrics"]
EQUIPMENT = {"cardiology": ["ecg"], "dermatology": ["dermatoscope"], "orthopedics": ["xray"]}
SURNAMES = [
    "Müller", "Keller", "Weber", "Brunner", "Frei", "Schmid", "Steiner", "Gerber",
    "Widmer", "Moser", "Baumann", "Hofer", "Roth", "Zimmermann", "Koch", "Berger",
]


def _doctor_slots(calendar: Calendar, rng: random.Random) -> list[int]:
    """A realistic weekly template: most weekdays off one afternoon or full day,
    applied across the whole horizon."""
    off_day = rng.randint(0, 4)
    morning_only = rng.randint(0, 4)
    slots: list[int] = []
    for week in range(calendar.weeks):
        for wd in range(5):
            d = week * 5 + wd
            if wd == off_day:
                continue
            half = calendar.slots_per_day // 2
            times = range(half) if wd == morning_only else range(calendar.slots_per_day)
            slots.extend(calendar.slot_for(d, t) for t in times)
    return sorted(slots)


def generate_calendar(
    *,
    weeks: int = 12,
    slots_per_day: int = 16,
    n_doctors: int = 6,
    n_rooms: int = 4,
    fill: float = 0.5,
    seed: int = 0,
    start_date: str = "2027-01-04",
    requests_per_slot_capacity: float = 1.15,
) -> CalendarInstance:
    """fill in [0,1]: fraction of doctor slot capacity to pre-book.

    Requests keep arriving (slightly more than capacity) and each is placed
    incrementally until the target fill is reached, mimicking months of phone
    calls at reception.
    """
    rng = random.Random(seed)
    calendar = Calendar(start_date, weeks, slots_per_day)
    total_slots = calendar.total_slots

    specs = SPECIALTIES[: max(2, min(len(SPECIALTIES), n_doctors))]
    doctors = []
    for i in range(n_doctors):
        doctors.append(Doctor(f"D{i+1}", f"Dr. {SURNAMES[i]}", specs[i % len(specs)], tuple(_doctor_slots(calendar, rng))))
    rooms = []
    for i in range(n_rooms):
        eq = [item for spec, items in EQUIPMENT.items() if rng.random() < 0.5 for item in items]
        rooms.append(Room(f"R{i+1}", f"Room {i+1}", tuple(sorted(set(eq)))))
    for spec, items in EQUIPMENT.items():
        if not any(set(items) <= set(r.equipment) for r in rooms):
            rooms[0] = Room(rooms[0].id, rooms[0].name, tuple(sorted(set(rooms[0].equipment) | set(items))))

    instance = Instance(
        name=f"calendar_{weeks}w_fill{int(fill*100)}_s{seed}",
        slots=list(range(total_slots)),
        slot_labels=calendar.labels(),
        doctors=doctors,
        rooms=rooms,
        appointments=[],
        description=f"Synthetic {weeks}-week calendar, fill={fill}, seed={seed}",
        calendar=calendar,
    )
    cal = CalendarInstance(instance, {})

    capacity = sum(len(d.available_slots) for d in doctors)
    target = int(capacity * fill)
    n_requests = int(capacity * requests_per_slot_capacity)
    booking_no = 0
    patient_no = 0
    for _ in range(n_requests):
        if len(cal.fixed) >= target:
            break
        patient_no += 1
        spec = rng.choice([d.specialty for d in doctors])
        day = rng.randint(0, calendar.days - 1)
        t0 = rng.randint(0, slots_per_day - 4)
        req = Appointment(
            f"X{patient_no:04d}", f"P{patient_no:04d}", spec,
            tuple(sorted(calendar.slots_on_days([day], list(range(t0, t0 + 4))))),
            tuple(EQUIPMENT.get(spec, [])) if rng.random() < 0.6 else (),
        )
        options = _options_for(cal, req, limit=slots_per_day * calendar.days)
        if not options:
            continue
        chosen = rng.choice(options[:3])  # reception picks one of the first offered slots
        booking_no += 1
        cal.fixed[f"B{booking_no:04d}"] = FixedBooking(
            f"B{booking_no:04d}", req.patient, spec, chosen.doctor, chosen.room, chosen.slot,
            tuple(req.required_equipment),
        )
    instance.description += f"; {len(cal.fixed)} bookings pre-placed"
    return cal


def calendar_to_dict(cal: CalendarInstance) -> dict:
    instance = cal.instance
    out = instance.to_dict()
    out["calendar"] = {
        "start_date": instance.calendar.start_date,
        "weeks": instance.calendar.weeks,
        "slots_per_day": instance.calendar.slots_per_day,
        "start_hour": instance.calendar.start_hour,
    }
    out["slots"] = instance.slots
    out["bookings"] = [
        {
            "id": b.id, "patient": b.patient, "specialty": b.specialty,
            "doctor": b.doctor, "room": b.room, "slot": b.slot,
            "required_equipment": list(b.required_equipment),
        }
        for b in sorted(cal.fixed.values(), key=lambda b: b.slot)
    ]
    return out
