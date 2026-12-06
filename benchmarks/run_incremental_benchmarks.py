"""Benchmarks for the incremental use cases (real-clinic workflow).

Scenarios, across fill rates 30% / 60% / 90%:
  1. book_request -- one new patient call, strict and relaxed preferences
  2. replan       -- one doctor out for one day; BT vs MRV+FC, plus how many
                     appointments had to move

usage: python benchmarks/run_incremental_benchmarks.py [--weeks 12] [--seeds 3]
"""

from __future__ import annotations

import argparse
import csv
import random
import time
from pathlib import Path

from clinicflow.bookings import book_request, make_request, replan
from clinicflow.calendar_generator import EQUIPMENT, generate_calendar

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "benchmarks" / "results"


def bench_booking(cal, rng, n_calls: int = 20) -> list[dict]:
    rows = []
    for i in range(n_calls):
        spec = rng.choice([d.specialty for d in cal.instance.doctors])
        day = rng.randint(0, cal.instance.calendar.days - 1)
        t0 = rng.randint(0, cal.instance.calendar.slots_per_day - 4)
        req = make_request(cal, f"BENCH{i}", spec, [day], list(range(t0, t0 + 2)),
                           tuple(EQUIPMENT.get(spec, [])) if rng.random() < 0.5 else ())
        res = book_request(cal, req)
        rows.append({
            "scenario": "book_request",
            "calendar": cal.instance.name,
            "detail": spec,
            "status": res.status,
            "options": len(res.options),
            "relaxed": res.relaxed or "",
            "ms": round(res.stats["runtime_s"] * 1000, 2),
        })
    return rows


def bench_replan(cal, day: int) -> list[dict]:
    rows = []
    for doc in cal.instance.doctors[:2]:
        for solver in ("BT", "BT+MRV", "BT+FC", "BT+MRV+FC"):
            res = replan(cal, unavailable_doctor=doc.id, days=[day], solver=solver, time_limit_s=60)
            rows.append({
                "scenario": "replan",
                "calendar": cal.instance.name,
                "detail": f"{doc.id} out day {day} / {solver}",
                "status": res.status,
                "options": "",
                "relaxed": f"moved={len(res.moved)} kept={len(res.kept)}",
                "ms": round(res.runtime_s * 1000, 1),
                "nodes": res.solver_stats.get("nodes", ""),
                "backtracks": res.solver_stats.get("backtracks", ""),
                "checks": res.solver_stats.get("constraint_checks", ""),
            })
    return rows


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--weeks", type=int, default=12)
    p.add_argument("--seeds", type=int, default=3)
    p.add_argument("--calls", type=int, default=20)
    args = p.parse_args()
    OUT.mkdir(exist_ok=True)

    rows: list[dict] = []
    for fill in (0.3, 0.6, 0.9):
        for seed in range(args.seeds):
            cal = generate_calendar(weeks=args.weeks, fill=fill, seed=100 + seed)
            rng = random.Random(seed)
            rows += bench_booking(cal, rng, args.calls)
            rows += bench_replan(cal, day=10 + seed)

    keys = ["scenario", "calendar", "detail", "status", "options", "relaxed", "ms", "nodes", "backtracks", "checks"]
    path = OUT / "incremental_results.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    print("wrote", path)

    # Summary per scenario/fill
    booking = [r for r in rows if r["scenario"] == "book_request"]
    replans = [r for r in rows if r["scenario"] == "replan"]
    print(f"\n{'scenario':<14}{'fill':<8}{'n':<8}{'booked/ok':<11}{'relaxed':<9}{'infeasible':<12}{'median ms':<10}")
    for fill in (0.3, 0.6, 0.9):
        sub = [r for r in booking if f"fill{int(fill*100)}" in r["calendar"]]
        ms = sorted(r["ms"] for r in sub)
        med = ms[len(ms) // 2] if ms else 0
        print(f"{'book_request':<14}{fill:<8}{len(sub):<8}"
              f"{sum(1 for r in sub if r['status']=='booked'):<11}"
              f"{sum(1 for r in sub if r['status']=='relaxed'):<9}"
              f"{sum(1 for r in sub if r['status']=='infeasible'):<12}{med:<10}")
    print(f"\n{'replan solver':<14}{'fill':<8}{'median ms':<12}{'median nodes':<14}{'median moved':<8}")
    for solver in ("BT", "BT+MRV", "BT+FC", "BT+MRV+FC"):
        for fill in (0.3, 0.6, 0.9):
            sub = [r for r in replans if r["detail"].endswith(" / " + solver) and f"fill{int(fill*100)}" in r["calendar"]
                   and r["status"] == "replanned"]
            if not sub:
                continue
            ms = sorted(r["ms"] for r in sub)
            nd = sorted(r["nodes"] for r in sub if r["nodes"] != "")
            mv = sorted(int(r["relaxed"].split()[0].split("=")[1]) for r in sub)
            print(f"{solver:<14}{fill:<8}{ms[len(ms)//2]:<12}{nd[len(nd)//2] if nd else '-':<14}{mv[len(mv)//2]:<8}")


if __name__ == "__main__":
    main()
