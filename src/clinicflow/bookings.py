"""Incremental booking and re-planning on a multi-day calendar.

Real-clinic workflow (per the professor's feedback): reception books
appointments one at a time, weeks or months ahead, into a calendar that is
already mostly fixed. This module implements the two daily operations:

  book_request   -- fit ONE new request around what is already booked
  replan         -- re-place the appointments hit by a disruption
                    (doctor or room unavailable) moving as few as possible

Fixed bookings never enter the search as variables. They prune the domains
of the appointments being placed, which is exactly what forward checking
does when reception says "Tuesday 10 is taken".
"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from pathlib import Path

from clinicflow.csp import Assignment, Domains, build_domains, conflicts, validate_schedule
from clinicflow.models import Appointment, Instance, Value, load_instance
from clinicflow.solvers import SOLVERS, backtracking_search


@dataclass(frozen=True)
class FixedBooking:
    """An appointment that already exists in the calendar and cannot move."""

    id: str
    patient: str
    specialty: str
    doctor: str
    room: str
    slot: int
    required_equipment: tuple[str, ...] = ()

    @property
    def value(self) -> Value:
        return Value(self.doctor, self.room, self.slot)


@dataclass
class CalendarInstance:
    """An Instance plus its fixed (already-booked) appointments."""

    instance: Instance
    fixed: dict[str, FixedBooking] = field(default_factory=dict)

    def slot_label(self, slot: int) -> str:
        return self.instance.slot_label(slot)

    def check_fixed(self) -> list[str]:
        """Fixed bookings must respect unary constraints and never clash."""
        errors: list[str] = []
        inst = self.instance
        for b in self.fixed.values():
            doc = inst.doctor_by_id.get(b.doctor)
            room = inst.room_by_id.get(b.room)
            if doc is None or room is None:
                errors.append(f"{b.id}: unknown doctor/room")
                continue
            if doc.specialty != b.specialty:
                errors.append(f"{b.id}: {doc.id} is {doc.specialty}, needs {b.specialty}")
            if b.slot not in doc.available_slots:
                errors.append(f"{b.id}: {doc.id} not available at {self.slot_label(b.slot)}")
            if inst.calendar is not None and not inst.calendar.valid(b.slot):
                errors.append(f"{b.id}: slot {b.slot} outside the calendar")
        seen: dict[tuple[str, str, int], str] = {}
        for b in self.fixed.values():
            for label, who in (("doctor", b.doctor), ("room", b.room), ("patient", b.patient)):
                key = (label, who, b.slot)
                if key in seen:
                    errors.append(f"{label} {who} double-booked at {self.slot_label(b.slot)}: {seen[key]} and {b.id}")
                else:
                    seen[key] = b.id
        return errors

    def occupancy(self) -> tuple[set, set, set]:
        """(doctor,slot), (room,slot) and (patient,slot) pairs blocked by fixed bookings."""
        doc_busy: set = set()
        room_busy: set = set()
        patient_busy: set = set()
        for b in self.fixed.values():
            doc_busy.add((b.doctor, b.slot))
            room_busy.add((b.room, b.slot))
            patient_busy.add((b.patient, b.slot))
        return doc_busy, room_busy, patient_busy

    def pruned_domains(self, instance: Instance | None = None) -> Domains:
        """Domains of the free appointments with every value that clashes with
        a fixed booking removed (forward checking against the past)."""
        inst = instance or self.instance
        doms = build_domains(inst)
        doc_busy, room_busy, patient_busy = self.occupancy()
        for appt in inst.appointments:
            doms[appt.id] = [
                v for v in doms[appt.id]
                if (v.doctor, v.slot) not in doc_busy
                and (v.room, v.slot) not in room_busy
                and (appt.patient, v.slot) not in patient_busy
            ]
        return doms


def load_calendar_instance(path: str | Path) -> CalendarInstance:
    import json

    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    instance = Instance.from_dict(data)
    fixed = {
        b["id"]: FixedBooking(
            id=b["id"],
            patient=b["patient"],
            specialty=b["specialty"],
            doctor=b["doctor"],
            room=b["room"],
            slot=int(b["slot"]),
            required_equipment=tuple(b.get("required_equipment", ())),
        )
        for b in data.get("bookings", [])
    }
    return CalendarInstance(instance, fixed)


def make_request(
    cal: CalendarInstance,
    patient: str,
    specialty: str,
    preferred_days: list[int],
    preferred_times: list[int] | None = None,
    required_equipment: tuple[str, ...] = (),
    request_id: str = "REQ",
) -> Appointment:
    """A patient request: preferred weekdays (indexes from the calendar start,
    0 = first Monday) and preferred slots-of-day. None for times means any."""
    calendar = cal.instance.calendar
    if calendar is None:
        raise ValueError("booking requests need a calendar instance")
    slots = calendar.slots_on_days(preferred_days, preferred_times)
    slots = [s for s in slots if s in cal.instance.slots]
    return Appointment(request_id, patient, specialty, tuple(sorted(slots)), required_equipment)


@dataclass
class BookingOption:
    doctor: str
    room: str
    slot: int
    label: str


@dataclass
class BookingResult:
    status: str  # "booked" | "relaxed" | "infeasible"
    options: list[BookingOption]
    relaxed: str | None = None  # which preference had to be dropped
    stats: dict = field(default_factory=dict)


def _options_for(cal: CalendarInstance, request: Appointment, limit: int) -> list[BookingOption]:
    """Feasible (doctor, room, slot) triples for a single request, found by
    intersecting the unary domain with the fixed bookings. Because a single
    new variable has no other free variables to interact with, this IS the
    complete forward-checking answer -- no search needed."""
    temp = copy.copy(cal.instance)
    temp.appointments = [request]
    doms = cal.pruned_domains(temp)
    out = []
    for v in sorted(doms[request.id], key=lambda v: v.slot):
        out.append(BookingOption(v.doctor, v.room, v.slot, cal.slot_label(v.slot)))
        if len(out) >= limit:
            break
    return out


def book_request(
    cal: CalendarInstance,
    request: Appointment,
    *,
    max_options: int = 8,
    relax: bool = True,
) -> BookingResult:
    """Try to fit one new request around the fixed calendar.

    If nothing fits the patient's stated preferences, drop them in stages
    (times first, then days) and report the earliest alternatives instead of
    a bare "no" -- what a receptionist actually does over the phone.
    """
    t0 = time.perf_counter()
    errors = cal.check_fixed()
    if errors:
        raise ValueError(f"fixed calendar is inconsistent: {errors[:3]}")
    options = _options_for(cal, request, max_options)
    if options:
        return BookingResult("booked", options, stats={"runtime_s": time.perf_counter() - t0})
    if not relax:
        return BookingResult("infeasible", [], stats={"runtime_s": time.perf_counter() - t0})

    calendar = cal.instance.calendar
    # Stage 1: keep the preferred days, drop the preferred times.
    wider = make_request(
        cal, request.patient, request.specialty,
        sorted({calendar.day_of(s) for s in request.allowed_slots}),
        None, tuple(request.required_equipment), request.id,
    )
    options = _options_for(cal, wider, max_options)
    if options:
        return BookingResult("relaxed", options, relaxed="time of day", stats={"runtime_s": time.perf_counter() - t0})
    # Stage 2: any day in the calendar.
    widest = make_request(
        cal, request.patient, request.specialty,
        list(range(calendar.days)), None, tuple(request.required_equipment), request.id,
    )
    options = _options_for(cal, widest, max_options)
    if options:
        return BookingResult("relaxed", options, relaxed="day and time", stats={"runtime_s": time.perf_counter() - t0})
    return BookingResult("infeasible", [], relaxed="day and time", stats={"runtime_s": time.perf_counter() - t0})


@dataclass
class ReplanResult:
    status: str  # "replanned" | "infeasible" | "timeout"
    moved: dict[str, tuple[Value, Value]]  # id -> (old, new)
    kept: list[str]
    assignment: Assignment | None
    solver_stats: dict
    runtime_s: float


def replan(
    cal: CalendarInstance,
    *,
    unavailable_doctor: str | None = None,
    unavailable_room: str | None = None,
    days: list[int] | None = None,
    slots: list[int] | None = None,
    solver: str = "BT+MRV+FC",
    time_limit_s: float | None = 30.0,
) -> ReplanResult:
    """Re-place the bookings hit by a disruption, moving as few as possible.

    Unavailable slots are removed from the doctor's availability (or the
    room's usable slots); bookings caught inside are unfixed and re-solved
    with value ordering that prefers each appointment's original slot.
    Everything untouched stays exactly where patients expect it -- the
    solver cannot displace a fixed booking, so this models a clinic that
    honours existing promises.
    """
    t0 = time.perf_counter()
    calendar = cal.instance.calendar
    if slots is not None:
        blocked = set(slots)
    elif calendar is not None and days is not None:
        blocked = set(calendar.slots_on_days(days))
    else:
        raise ValueError("pass either slot ids or calendar day indexes")

    new_inst = copy.deepcopy(cal.instance)
    if unavailable_doctor is not None:
        doc = new_inst.doctor_by_id[unavailable_doctor]
        new_inst.doctors[new_inst.doctors.index(doc)] = type(doc)(
            doc.id, doc.name, doc.specialty, tuple(s for s in doc.available_slots if s not in blocked)
        )
        new_inst.__post_init__()

    def hits(b: FixedBooking) -> bool:
        if b.slot not in blocked:
            return False
        if unavailable_doctor is not None and b.doctor == unavailable_doctor:
            return True
        if unavailable_room is not None and b.room == unavailable_room:
            return True
        return False

    affected = {aid: b for aid, b in cal.fixed.items() if hits(b)}
    if not affected:
        return ReplanResult("replanned", {}, [], None, {}, time.perf_counter() - t0)

    kept_fixed = {aid: b for aid, b in cal.fixed.items() if aid not in affected}
    working = CalendarInstance(new_inst, kept_fixed)

    new_inst.appointments = [
        Appointment(b.id, b.patient, b.specialty, tuple(new_inst.slots), tuple(b.required_equipment))
        for b in affected.values()
    ]
    doms = working.pruned_domains(new_inst)
    wipeouts = [aid for aid, dom in doms.items() if not dom]
    if wipeouts:
        return ReplanResult("infeasible", {}, [], None, {"wipeout": wipeouts}, time.perf_counter() - t0)

    if unavailable_room is not None:
        # A room out of service cannot be used during the blocked window even
        # for appointments whose original booking was elsewhere on that room.
        for aid in doms:
            doms[aid] = [v for v in doms[aid] if not (v.room == unavailable_room and v.slot in blocked)]
        wipeouts = [aid for aid, dom in doms.items() if not dom]
        if wipeouts:
            return ReplanResult("infeasible", {}, [], None, {"wipeout": wipeouts}, time.perf_counter() - t0)

    def best_preferred(dom: list[Value], orig: Value) -> Value | None:
        """Closest still-legal value to the original booking: exact match if it
        survived, otherwise same time with the same doctor in another room,
        then same time, then same doctor. A room outage should not move the
        patient's clock time when another room is free at that time."""
        if orig in dom:
            return orig
        for pred in (
            lambda v: v.slot == orig.slot and v.doctor == orig.doctor,
            lambda v: v.slot == orig.slot,
            lambda v: v.doctor == orig.doctor,
        ):
            match = next((v for v in dom if pred(v)), None)
            if match is not None:
                return match
        return None

    preferred = {}
    for aid, b in affected.items():
        best = best_preferred(doms[aid], b.value)
        if best is not None:
            preferred[aid] = best
    config = {
        "BT": {"ordering": "static", "inference": None},
        "BT+MRV": {"ordering": "mrv", "inference": None},
        "BT+FC": {"ordering": "static", "inference": "fc"},
        "BT+MRV+MAC": {"ordering": "mrv", "inference": "mac"},
    }.get(solver, {"ordering": "mrv", "inference": "fc"})

    # Iterative deepening on the number of patient-visible moves (a move = the
    # appointment's time changes), exactly as the proposal specifies: level k
    # is a plain CSP that may change at most k times, so the first level that
    # yields a solution is provably move-minimal. A same-time doctor/room swap
    # costs nothing, because the patient only feels the clock time.
    #
    # Phase 1 finds ANY valid re-plan greedily (cheap, thanks to the
    # same-time-first ordering). Phase 2 then deepens k = 0, 1, 2, ...; the
    # first level that solves is the provable minimum. If the proof does not
    # finish inside the time limit, the greedy solution is returned with
    # proven_minimal=False plus how far the proof got -- the proposal's
    # documented fallback (any valid reassignment, moves counted).
    original = {aid: b.value for aid, b in affected.items()}
    deadline = time.perf_counter() + time_limit_s if time_limit_s else None

    def remaining() -> float | None:
        return max(0.1, deadline - time.perf_counter()) if deadline else None

    greedy = backtracking_search(
        new_inst, name=solver, time_limit_s=remaining(),
        preferred=preferred, domains=doms, original=original, move_budget=len(affected), **config,
    )
    levels: list[dict] = []
    if greedy.status != "solved" or greedy.assignment is None:
        runtime = time.perf_counter() - t0
        return ReplanResult(greedy.status if greedy.status == "timeout" else "infeasible",
                            {}, [], None, greedy.stats.as_dict(), runtime)

    def time_moves(solution: Assignment) -> int:
        return sum(1 for aid, v in solution.items() if v.slot != original[aid].slot)

    res = greedy
    best_moves = time_moves(greedy.assignment)
    proven_minimal = False
    highest_refuted = -1
    for k in range(0, best_moves):
        if deadline and time.perf_counter() >= deadline:
            break
        attempt = backtracking_search(
            new_inst, name=solver, time_limit_s=remaining(),
            preferred=preferred, domains=doms, original=original, move_budget=k, **config,
        )
        levels.append({"k": k, "status": attempt.status, "nodes": attempt.stats.nodes,
                       "backtracks": attempt.stats.backtracks})
        if attempt.status == "timeout":
            break
        if attempt.status == "infeasible":
            highest_refuted = k
            continue
        if attempt.assignment is not None:
            # First solved level in upward order: provably minimal.
            res = attempt
            best_moves = time_moves(attempt.assignment)
            proven_minimal = True
            break
    runtime = time.perf_counter() - t0

    # Completing the loop means every level below best_moves was refuted, so
    # the incumbent is proven minimal even though no level-k attempt "solved".
    if not proven_minimal and highest_refuted >= best_moves - 1:
        proven_minimal = True

    stats = res.stats.as_dict()
    stats["levels"] = levels
    stats["min_moves_level"] = best_moves if proven_minimal else None
    stats["proven_minimal"] = proven_minimal
    stats["refuted_up_to"] = highest_refuted
    stats["time_moves"] = time_moves(res.assignment)

    moved: dict[str, tuple[Value, Value]] = {}
    kept: list[str] = []
    for aid, b in affected.items():
        new_v = res.assignment[aid]
        if new_v == b.value:
            kept.append(aid)
        else:
            moved[aid] = (b.value, new_v)

    # The re-plan must still be a valid schedule once merged with the fixed bookings.
    merged_errors = validate_schedule(new_inst, res.assignment)
    for aid in list(kept_fixed):
        b = kept_fixed[aid]
        for v in res.assignment.values():
            if v.slot == b.slot and (v.doctor == b.doctor or v.room == b.room):
                merged_errors.append(f"{aid}: re-plan collides with fixed booking {b.id}")
    if merged_errors:
        return ReplanResult("infeasible", {}, [], None, {"validator": merged_errors}, runtime)

    stats["time_changes"] = sum(1 for old, new in moved.values() if old.slot != new.slot)
    stats["resource_only_changes"] = len(moved) - stats["time_changes"]
    return ReplanResult("replanned", moved, sorted(kept), res.assignment, stats, runtime)
