"""Solver vs greedy human-receptionist baseline on re-planning.

Generates calendars at 65% and 90% fill, knocks out one doctor for a day,
and compares the provably-minimal CSP re-planner with greedy first-fit
(the best a careful human does by hand: keep the patient's time if a
colleague or another room can cover, otherwise earliest free slot).
"""
import sys

sys.path.insert(0, "src")

from clinicflow.bookings import replan
from clinicflow.calendar_generator import generate_calendar
from clinicflow.greedy import greedy_replan

print(f"{'fill':>4} {'seed':>4} {'case':>6} {'aff':>3} | greedy {'st':>9} {'tmv':>3} | "
      f"solver {'st':>9} {'tmv':>4} {'prov':>5} {'ms':>6}")
agg = {}
for fill in (0.65, 0.9):
    for seed in (11, 12, 13):
        cal = generate_calendar(weeks=12, slots_per_day=16, fill=fill, seed=seed)
        inst = cal.instance
        capacity = sum(len(d.available_slots) for d in inst.doctors)
        achieved = len(cal.fixed) / capacity if capacity else 0
        print(f"# target fill {fill}: achieved {achieved:.0%} ({len(cal.fixed)} bookings)")
        for doc, day in [(inst.doctors[0].id, 10), (inst.doctors[2].id, 20), (inst.doctors[4].id, 30)]:
            g = greedy_replan(cal, unavailable_doctor=doc, days=[day])
            r = replan(cal, unavailable_doctor=doc, days=[day], solver="BT+MRV+FC", time_limit_s=25.0)
            stt = r.solver_stats
            aff = len(r.moved) if r.moved else len(g.moves or {})
            print(f"{fill:>4} {seed:>4} {doc+str(day):>6} {aff:>3} | {g.status:>9} {g.time_changes:>3} | "
                  f"{r.status:>9} {str(stt.get('time_changes')):>4} {str(stt.get('proven_minimal')):>5} "
                  f"{round(r.runtime_s*1000, 1):>6}")
            a = agg.setdefault(fill, dict(n=0, gfail=0, gtmv=0, stmv=0, worse=0, gap=(0, 0)))
            a["n"] += 1
            if g.status == "failed":
                a["gfail"] += 1
            else:
                a["gtmv"] += g.time_changes
            if r.status == "replanned":
                stm = stt.get("time_changes") or 0
                a["stmv"] += stm
                if g.status == "replanned" and g.time_changes > stm:
                    a["worse"] += 1
                    if g.time_changes - stm > a["gap"][0]:
                        a["gap"] = (g.time_changes - stm, (g.time_changes, stm))

print()
for fill, a in sorted(agg.items()):
    pct = round((a["gtmv"] - a["stmv"]) / max(a["gtmv"], 1) * 100)
    print(f"fill {fill}: {a['n']} scenarios | greedy total time-moves {a['gtmv']} vs solver {a['stmv']} "
          f"({a['gtmv']-a['stmv']} fewer patient disruptions, -{pct}%) | greedy failures {a['gfail']} | "
          f"greedy strictly worse in {a['worse']}/{a['n']} cases, worst case {a['gap'][1]}")
