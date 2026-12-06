"""Greedy first-fit vs CSP solver on the batch (waiting-list) puzzles.

The greedy baseline is the human method: take the waiting list top-down,
give each patient the first doctor/room/slot that does not visibly clash,
never undo a decision. On tightly-constrained days this fails where
systematic search succeeds — that gap is the case for the system.
"""
import sys

sys.path.insert(0, "src")

from clinicflow.models import load_instance
from clinicflow.solvers.backtracking import backtracking_search
from clinicflow.csp import validate_schedule
from clinicflow.models import Value


def greedy_batch(inst):
    assign = {}
    for appt in inst.appointments:
        placed = None
        for d in inst.doctors:
            if placed:
                break
            if d.specialty != appt.specialty:
                continue
            for s in appt.allowed_slots:
                if s not in set(d.available_slots):
                    continue
                if any(v[0] == d.id and v[2] == s for v in assign.values()):
                    continue
                # patient clash: this patient already has another appointment at s
                pat_by_id = {a.id: a.patient for a in inst.appointments}
                if any(v[2] == s and pat_by_id[aid] == appt.patient
                       for aid, v in assign.items()):
                    continue
                for r in inst.rooms:
                    if not set(appt.required_equipment).issubset(set(r.equipment)):
                        continue
                    if any(v[1] == r.id and v[2] == s for v in assign.values()):
                        continue
                    placed = Value(d.id, r.id, s)
                    break
                if placed:
                    break
        if placed is None:
            return None
        assign[appt.id] = placed
    return assign


print(f"{'case':28} {'greedy (human first-fit)':26} {'solver BT+MRV+FC'}")
for f in ["data/small_case.json", "data/medium_case.json",
          "data/large_case.json", "data/impossible_case.json"]:
    inst = load_instance(f)
    g = greedy_batch(inst)
    r = backtracking_search(inst, name="BT+MRV+FC", time_limit_s=10.0)
    gtxt = "failed (no slot)" if g is None else (
        "solved, valid" if not validate_schedule(inst, g) else "solved, INVALID")
    print(f"{f:28} {gtxt:26} {r.status} "
          f"({'proof' if r.status != 'solved' else 'verified'})")
