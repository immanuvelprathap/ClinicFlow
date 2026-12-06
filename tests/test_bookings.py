"""Tests for incremental booking and re-planning on multi-day calendars."""

import pytest

from clinicflow.bookings import (
    FixedBooking,
    book_request,
    load_calendar_instance,
    make_request,
    replan,
)
from clinicflow.calendar import Calendar
from clinicflow.calendar_generator import calendar_to_dict, generate_calendar
from clinicflow.models import Instance

DATA_FILES = __import__("pathlib").Path(__file__).resolve().parents[1] / "data"


@pytest.fixture(scope="module")
def cal():
    return generate_calendar(weeks=8, slots_per_day=16, n_doctors=6, n_rooms=4, fill=0.5, seed=3)


def test_generated_calendar_is_internally_consistent(cal):
    assert cal.fixed, "generator should place some bookings"
    assert cal.check_fixed() == []


def test_fixed_bookings_respect_doctor_availability(cal):
    for b in cal.fixed.values():
        doc = cal.instance.doctor_by_id[b.doctor]
        assert b.slot in doc.available_slots


def test_book_request_finds_slots_inside_preferences(cal):
    req = make_request(cal, "TestPatient", "general", preferred_days=[2, 3], preferred_times=[4, 5, 6, 7])
    res = book_request(cal, req)
    assert res.status in ("booked", "relaxed")
    if res.status == "booked":
        for opt in res.options:
            assert opt.slot in req.allowed_slots
            doc = cal.instance.doctor_by_id[opt.doctor]
            assert doc.specialty == "general"
            assert opt.slot in doc.available_slots


def test_booked_slot_never_collides_with_fixed(cal):
    req = make_request(cal, "TestPatient2", "cardiology", preferred_days=[5, 6], required_equipment=("ecg",))
    res = book_request(cal, req)
    assert res.options
    doc_busy, room_busy, _ = cal.occupancy()
    for opt in res.options:
        assert (opt.doctor, opt.slot) not in doc_busy
        assert (opt.room, opt.slot) not in room_busy


def test_impossible_request_relaxes_or_reports_infeasible(cal):
    # One exact 30-minute slot on one day, cardiology + ECG: very likely taken
    # or unavailable; the answer must be a graceful fallback, never a crash.
    req = make_request(cal, "TestPatient3", "cardiology", preferred_days=[10], preferred_times=[4],
                       required_equipment=("ecg",))
    res = book_request(cal, req)
    assert res.status in ("booked", "relaxed", "infeasible")
    if res.status == "relaxed":
        assert res.relaxed in ("time of day", "day and time")
        assert res.options


def test_calendar_roundtrip_through_json(cal, tmp_path):
    path = tmp_path / "cal.json"
    import json

    path.write_text(json.dumps(calendar_to_dict(cal)), encoding="utf-8")
    loaded = load_calendar_instance(path)
    assert loaded.instance.calendar is not None
    assert len(loaded.fixed) == len(cal.fixed)
    assert loaded.check_fixed() == []
    assert loaded.instance.slots == cal.instance.slots


def test_replan_moves_only_affected_bookings(cal):
    doc_id = cal.instance.doctors[0].id
    day = 4
    before = {aid: b for aid, b in cal.fixed.items() if b.doctor == doc_id}
    res = replan(cal, unavailable_doctor=doc_id, days=[day], solver="BT+MRV+FC")
    assert res.status in ("replanned", "infeasible")
    if res.status != "replanned":
        pytest.skip("scenario infeasible at this fill rate")
    affected_ids = {aid for aid, b in before.items() if cal.instance.calendar.slot_for(day, 0)
                    <= b.slot < cal.instance.calendar.slot_for(day + 1, 0)}
    assert set(res.moved) | set(res.kept) == affected_ids


def test_replan_result_avoids_blocked_slots(cal):
    doc_id = cal.instance.doctors[1].id
    day = 6
    calendar = cal.instance.calendar
    blocked = set(calendar.slots_on_days([day]))
    res = replan(cal, unavailable_doctor=doc_id, days=[day], solver="BT+MRV+FC")
    if res.status != "replanned":
        pytest.skip("scenario infeasible at this fill rate")
    for aid, (old, new) in res.moved.items():
        assert new.slot not in blocked or new.doctor != doc_id
        # a moved booking must never reuse the doctor in the blocked window
        if new.doctor == doc_id:
            assert new.slot not in blocked


def test_replan_never_displaces_unaffected_fixed(cal):
    doc_id = cal.instance.doctors[0].id
    res = replan(cal, unavailable_doctor=doc_id, days=[4], solver="BT+MRV+FC")
    if res.status != "replanned":
        pytest.skip("scenario infeasible at this fill rate")
    # No new assignment may occupy a resource/slot pair held by a booking that
    # was not part of the re-plan.
    affected = set(res.moved) | set(res.kept)
    doc_busy, room_busy, patient_busy = cal.occupancy()
    for aid, v in res.assignment.items():
        assert aid in affected
    for aid, b in cal.fixed.items():
        if aid in affected:
            continue
        for v in res.assignment.values():
            assert not (v.slot == b.slot and (v.doctor == b.doctor or v.room == b.room))


def test_mrvfc_needs_fewer_nodes_than_plain_bt(cal):
    doc_id = cal.instance.doctors[2].id
    bt = replan(cal, unavailable_doctor=doc_id, days=[8], solver="BT")
    fc = replan(cal, unavailable_doctor=doc_id, days=[8], solver="BT+MRV+FC")
    if bt.status != "replanned" or fc.status != "replanned":
        pytest.skip("scenario infeasible at this fill rate")
    assert fc.solver_stats["nodes"] <= bt.solver_stats["nodes"]


def test_room_unavailability_replans(cal):
    res = replan(cal, unavailable_room="R1", days=[4], solver="BT+MRV+FC")
    assert res.status in ("replanned", "infeasible")
    if res.status == "replanned":
        blocked = set(cal.instance.calendar.slots_on_days([4]))
        for aid, (old, new) in res.moved.items():
            if new.slot in blocked:
                assert new.room != "R1"


def test_old_single_day_instances_still_load():
    from clinicflow.models import load_instance

    inst = load_instance(DATA_FILES / "small_case.json")
    assert inst.calendar is None
    assert len(inst.appointments) == 8


def test_iterative_deepening_finds_minimal_moves(cal):
    doc_id = cal.instance.doctors[0].id
    res = replan(cal, unavailable_doctor=doc_id, days=[4], solver="BT+MRV+FC")
    if res.status != "replanned":
        pytest.skip("scenario infeasible at this fill rate")
    levels = res.solver_stats.get("levels", [])
    assert levels, "iterative deepening levels should be recorded"
    # every level below the solution level must have failed, and when the proof
    # completed, the reported minimum equals the actual number of time changes
    assert all(l["status"] != "solved" for l in levels[:-1])
    actual_time_changes = sum(1 for old, new in res.moved.values() if old.slot != new.slot)
    assert res.solver_stats["time_changes"] == actual_time_changes
    if res.solver_stats.get("proven_minimal"):
        assert res.solver_stats["min_moves_level"] == actual_time_changes


def test_move_budget_prunes_time_changes():
    """Unit test of the budget mechanics on a handcrafted instance."""
    from clinicflow.models import Appointment, Doctor, Instance, Room, Value
    from clinicflow.solvers.backtracking import backtracking_search

    slots = [0, 1]
    inst = Instance(
        name="budget-test",
        slots=slots,
        slot_labels={0: "08:00", 1: "08:30"},
        doctors=[Doctor("D1", "Dr. A", "general", (0, 1)), Doctor("D2", "Dr. B", "general", (0, 1))],
        rooms=[Room("R1", "Room 1")],
        appointments=[Appointment("X", "PX", "general", (0, 1)), Appointment("Y", "PY", "general", (0, 1))],
    )
    doms = {
        "X": [Value("D1", "R1", 0), Value("D2", "R1", 1)],
        "Y": [Value("D2", "R1", 0), Value("D1", "R1", 1)],
    }
    original = {"X": Value("D1", "R1", 0), "Y": Value("D2", "R1", 0)}
    # budget 0: nothing may change time -> X and Y both need slot 0 but share
    # room R1 at slot 0 in every combination -> infeasible
    res0 = backtracking_search(inst, domains={k: list(v) for k, v in doms.items()},
                               original=original, move_budget=0, ordering="mrv", inference="fc")
    assert res0.status == "infeasible"
    # budget 1: exactly one of them moves to slot 1 -> solved, exactly one time change
    res1 = backtracking_search(inst, domains={k: list(v) for k, v in doms.items()},
                               original=original, move_budget=1, ordering="mrv", inference="fc")
    assert res1.status == "solved"
    changes = sum(1 for v in ("X", "Y") if res1.assignment[v].slot != original[v].slot)
    assert changes == 1
