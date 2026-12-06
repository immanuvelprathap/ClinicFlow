"""Greedy 'human receptionist' baseline.

What a person at the front desk actually does: scan the calendar in
chronological order, take the first doctor/room combination that looks
free for each appointment, never look ahead, never undo a decision.
No backtracking, no inference — so it is fast but sometimes reports
'no slot' where one exists, and re-plans with more patient moves than
necessary.
"""

from __future__ import annotations

from dataclasses import dataclass

from .bookings import CalendarInstance, FixedBooking, Appointment


@dataclass
class GreedyResult:
    status: str               # 'booked' | 'replanned' | 'failed'
    choice: tuple | None = None
    moves: dict | None = None  # booking id -> (old, new)
    time_changes: int = 0
    detail: str = ""


def _free(cal: CalendarInstance, doctor, room, slot) -> bool:
    doc_busy, room_busy, _ = cal.occupancy()
    return (doctor, slot) not in doc_busy and (room, slot) not in room_busy


def greedy_book(cal: CalendarInstance, req: Appointment) -> GreedyResult:
    """First-fit scan in chronological order over the whole calendar."""
    inst = cal.instance
    doc_busy, room_busy, pat_busy = cal.occupancy()
    times = sorted(req.allowed_slots)
    for slot in times:
        if (req.patient, slot) in pat_busy:
            continue
        for d in inst.doctors:
            if d.specialty != req.specialty or slot not in d.available_slots:
                continue
            if (d.id, slot) in doc_busy:
                continue
            for r in inst.rooms:
                if not req.required_equipment.issubset(set(r.equipment)):
                    continue
                if (r.id, slot) in room_busy:
                    continue
                return GreedyResult("booked", choice=(d.id, r.id, slot),
                                    detail="first-fit chronological scan")
    return GreedyResult("failed", detail="no slot found by first-fit scan")


def greedy_replan(cal: CalendarInstance, unavailable_doctor: str, days: list[int]) -> GreedyResult:
    """Re-place each affected appointment one at a time, earliest free slot first.

    Like a receptionist with a phone list: handle the earliest appointment
    first, grab the first free slot with the right specialty/equipment,
    never revisit earlier decisions.
    """
    inst = cal.instance
    horizon = inst.calendar.total_slots
    affected = sorted(
        (b for b in cal.fixed.values()
         if b.doctor == unavailable_doctor and b.slot // inst.calendar.slots_per_day in days),
        key=lambda b: b.slot)
    if not affected:
        return GreedyResult("replanned", moves={}, time_changes=0, detail="nothing affected")

    doc_busy, room_busy, pat_busy = cal.occupancy()
    # free the affected bookings before re-placing them (like the real process)
    moves: dict = {}
    placed: list[tuple] = []
    for b in affected:
        doc_busy.discard((b.doctor, b.slot))
        room_busy.discard((b.room, b.slot))
        pat_busy.discard((b.patient, b.slot))

    time_changes = 0
    failed = False
    for b in affected:
        # a human keeps the same doctor where possible (patient knows them)
        best = None
        # humans prefer the patient's original doctor, then any same-specialty doctor
        docs_ordered = sorted(inst.doctors, key=lambda d: d.id != b.doctor)
        # first ask: can this patient keep their time in another room or with a
        # same-specialty colleague? (the out doctor cannot — they are away that day)
        keepers = [d for d in docs_ordered if d.id != unavailable_doctor]
        for d in keepers:
            if best is not None:
                break
            if d.specialty == b.specialty and b.slot in set(d.available_slots) \
                    and (d.id, b.slot) not in doc_busy:
                for r in inst.rooms:
                    if set(b.required_equipment).issubset(set(r.equipment)) \
                            and (r.id, b.slot) not in room_busy:
                        best = (d.id, r.id, b.slot)
                        break
        if best is None:
            for slot in range(horizon):
                if (b.patient, slot) in pat_busy:
                    continue
                slot_day = slot // inst.calendar.slots_per_day
                cand_doc = None
                for d in docs_ordered:
                    if d.id == unavailable_doctor and slot_day in days:
                        continue  # doctor is out that day
                    if d.specialty == b.specialty and slot in set(d.available_slots) \
                            and (d.id, slot) not in doc_busy:
                        cand_doc = d.id
                        break
                if cand_doc is None:
                    continue
                for r in inst.rooms:
                    if not set(b.required_equipment).issubset(set(r.equipment)):
                        continue
                    if (r.id, slot) in room_busy:
                        continue
                    best = (cand_doc, r.id, slot)
                    break
                if best:
                    break
        if best is None:
            failed = True
            break
        nd, nr, ns = best
        new = FixedBooking(b.id, b.patient, b.specialty, nd, nr, ns, tuple(b.required_equipment))
        moves[b.id] = (b, new)
        placed.append(best)
        doc_busy.add((nd, ns))
        room_busy.add((nr, ns))
        pat_busy.add((b.patient, ns))
        if ns != b.slot:
            time_changes += 1

    if failed:
        return GreedyResult("failed", moves=moves, time_changes=time_changes,
                            detail="first-fit could not re-place every appointment")
    return GreedyResult("replanned", moves=moves, time_changes=time_changes,
                        detail="first-fit chronological scan")

