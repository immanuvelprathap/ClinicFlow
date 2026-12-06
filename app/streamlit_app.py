"""ClinicFlow demo UI.  Run:  streamlit run app/streamlit_app.py"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from clinicflow.bookings import (  # noqa: E402
    FixedBooking,
    book_request,
    load_calendar_instance,
    make_request,
    replan,
)
from clinicflow.calendar_generator import EQUIPMENT  # noqa: E402
from clinicflow.csp import build_domains, validate_schedule  # noqa: E402
from clinicflow.generator import generate  # noqa: E402
from clinicflow.models import Instance, load_instance  # noqa: E402
from clinicflow.solvers import SOLVERS  # noqa: E402
from clinicflow.timetable import timetable_grid  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

st.set_page_config(page_title="ClinicFlow", page_icon="🏥", layout="wide")
st.title("ClinicFlow — clinic scheduling as a CSP")
st.caption("Backtracking → MRV → Forward Checking → AC-3 (Intro to AI, Lecture 04)")

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]


def get_calendar():
    if "calendar" not in st.session_state:
        st.session_state["calendar"] = load_calendar_instance(DATA / "calendar_demo.json")
    return st.session_state["calendar"]


def day_index(week: int, weekday: int) -> int:
    return (week - 1) * 5 + weekday


tab_book, tab_replan, tab_cal, tab_batch = st.tabs(
    ["📞 Book a request", "🚨 Doctor out — re-planning", "🗓 Calendar", "📋 Waiting list / batch puzzle"]
)


# ---------------------------------------------------------------- book a request
with tab_book:
    cal = get_calendar()
    inst = cal.instance
    calendar = inst.calendar
    st.subheader("Reception view: a new patient calls")
    st.write(
        f"The clinic calendar for **{inst.name}** is already booked **~65%** "
        f"({len(cal.fixed)} appointments over {calendar.weeks} weeks). "
        "The new request must fit around everything already promised."
    )
    specs = sorted({d.specialty for d in inst.doctors})
    c1, c2, c3 = st.columns(3)
    patient = c1.text_input("Patient name", "Muster")
    spec = c2.selectbox("Visit type (specialty)", specs)
    week = c3.slider("Preferred week", 1, calendar.weeks, 2)
    c4, c5 = st.columns(2)
    days_wanted = c4.multiselect("Preferred weekdays", WEEKDAYS, default=[WEEKDAYS[1], WEEKDAYS[2]])
    time_pref = c5.radio("Time of day", ["any", "morning (08:00–12:00)", "afternoon (12:00–16:00)"], horizontal=True)
    default_eq = tuple(EQUIPMENT.get(spec, []))
    eq = st.multiselect("Required equipment", sorted({e for r in inst.rooms for e in r.equipment}),
                        default=list(default_eq))

    if st.button("Find slots", type="primary", key="book"):
        if not days_wanted:
            st.warning("Pick at least one weekday.")
            st.stop()
        times = None
        if time_pref.startswith("morning"):
            times = list(range(0, 8))
        elif time_pref.startswith("afternoon"):
            times = list(range(8, 16))
        day_idxs = sorted(day_index(week, WEEKDAYS.index(d)) for d in days_wanted)
        req = make_request(cal, patient, spec, day_idxs, times, tuple(eq))
        res = book_request(cal, req)
        st.session_state["book_result"] = res
        st.session_state["book_req"] = (patient, spec, tuple(eq))

    res = st.session_state.get("book_result")
    if res:
        if res.status == "infeasible":
            st.error("No conflict-free slot exists in the whole 3-month calendar — "
                     "the system can *prove* it, instead of the patient waiting for a callback that never comes.")
        else:
            if res.status == "relaxed":
                st.warning(f"Nothing free at the preferred **{res.relaxed}** — "
                           "here are the earliest alternatives instead (what a good receptionist offers).")
            else:
                st.success(f"{len(res.options)} conflict-free options inside the patient's wishes "
                           f"(answered in {res.stats['runtime_s']*1000:.0f} ms)")
            rows = [{"when": o.label, "doctor": inst.doctor_by_id[o.doctor].name, "room": inst.room_by_id[o.room].name}
                    for o in res.options]
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
            if st.button("Book the first option", key="confirm"):
                o = res.options[0]
                p, s, eq_fixed = st.session_state["book_req"]
                n = len(cal.fixed) + 1
                cal.fixed[f"N{n:04d}"] = FixedBooking(f"N{n:04d}", p, s, o.doctor, o.room, o.slot, eq_fixed)
                st.success(f"Booked: {p} — {o.label} with {inst.doctor_by_id[o.doctor].name} "
                           f"in {inst.room_by_id[o.room].name}. The calendar now has {len(cal.fixed)} fixed appointments; "
                           "every later request will see this slot as taken.")
                st.session_state.pop("book_result")


# ---------------------------------------------------------------- doctor out
with tab_replan:
    cal = get_calendar()
    inst = cal.instance
    calendar = inst.calendar
    st.subheader("Disruption: a doctor is unavailable")
    st.write(
        "Re-planning must move the affected appointments while changing the **fewest patient times possible**. "
        "Each level *k* of iterative deepening is a plain CSP allowing at most *k* time changes — "
        "the first level that solves is provably minimal."
    )
    c1, c2, c3 = st.columns(3)
    doc = c1.selectbox("Doctor", inst.doctors, format_func=lambda d: f"{d.name} ({d.specialty})")
    week_r = c2.slider("Week", 1, calendar.weeks, 2, key="week_replan")
    days_hit = c3.multiselect("Days out", WEEKDAYS, default=[WEEKDAYS[0]], key="days_replan")
    c4, c5 = st.columns(2)
    solvers = c4.multiselect("Compare solvers", ["BT", "BT+MRV", "BT+FC", "BT+MRV+FC"],
                             default=["BT", "BT+MRV+FC"], key="solvers_replan")
    limit = c5.slider("Time limit per solver (s)", 2, 30, 10, key="limit_replan")

    if st.button("Re-plan", type="primary", key="replan"):
        if not days_hit:
            st.warning("Pick at least one day.")
            st.stop()
        didxs = sorted(day_index(week_r, WEEKDAYS.index(d)) for d in days_hit)
        out = {}
        with st.spinner("Re-planning per solver..."):
            for s in solvers:
                out[s] = replan(cal, unavailable_doctor=doc.id, days=didxs, solver=s, time_limit_s=float(limit))
        st.session_state["replan_results"] = out
        st.session_state["replan_didxs"] = didxs
        st.session_state["replan_doc"] = doc.id

    rr = st.session_state.get("replan_results")
    if rr:
        rows = []
        for s, r in rr.items():
            stt = r.solver_stats
            rows.append({
                "solver": s, "status": r.status,
                "moved (any)": len(r.moved),
                "time changes": stt.get("time_changes", "—"),
                "same-time swaps": stt.get("resource_only_changes", "—"),
                "minimal?": ("proven" if stt.get("proven_minimal") else "best-effort") if r.status == "replanned" else "—",
                "nodes": stt.get("nodes", "—"),
                "ms": round(r.runtime_s * 1000, 1),
            })
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

        def impact(r):
                stt = r.solver_stats
                return (stt.get("time_changes", 10**9), stt.get("resource_only_changes", 10**9))
        best = min((s for s, r in rr.items() if r.status == "replanned"), key=lambda s: impact(rr[s]), default=None)
        if best is None:
            st.error("No solver found a valid re-plan in the time limit.")
        else:
            r = rr[best]
            st.markdown(f"**Moves ({best})** — same-time doctor/room swaps are free for the patient; "
                        "only time changes count as disruption.")
            moves = []
            for aid, (old, new) in sorted(r.moved.items()):
                b_info = aid
                old_s = f"{cal.slot_label(old.slot)} · {inst.doctor_by_id[old.doctor].name} · {inst.room_by_id[old.room].name}"
                new_s = f"{cal.slot_label(new.slot)} · {inst.doctor_by_id[new.doctor].name} · {inst.room_by_id[new.room].name}"
                kind = "time changed" if old.slot != new.slot else "same time, resource swap"
                moves.append({"appointment": b_info, "was": old_s, "now": new_s, "patient impact": kind})
            if moves:
                st.dataframe(pd.DataFrame(moves), width="stretch", hide_index=True)
            else:
                st.success("No booking had to move at all.")
            lv = rr[best].solver_stats.get("levels", [])
            if lv:
                with st.expander("Iterative deepening: how each level fared"):
                    st.dataframe(pd.DataFrame(lv), width="stretch", hide_index=True)
                    st.caption("Levels below k are *proven* impossible — that proof is what makes the answer minimal, "
                               "not just good.")

            # ---- visual: where the patients sit, before vs after ----
            didxs = st.session_state.get("replan_didxs", [])
            out_doc = st.session_state.get("replan_doc")
            moved_ids = set(r.moved)
            new_by_id = {aid: new for aid, (old, new) in r.moved.items()}

            def who_at(d_id, s, after):
                """(patient, booking_id) occupying doctor d_id at slot s, or None."""
                if not after:
                    b = next((b for b in cal.fixed.values() if b.doctor == d_id and b.slot == s), None)
                    return (b.patient, b.id) if b else None
                b = next((b for b in cal.fixed.values()
                          if b.id not in moved_ids and b.doctor == d_id and b.slot == s), None)
                if b:
                    return (b.patient, b.id)
                for aid, nv in new_by_id.items():
                    if nv.doctor == d_id and nv.slot == s:
                        return (cal.fixed[aid].patient, aid)
                return None

            def day_grid(d_idx, after):
                slots = calendar.slots_on_days([d_idx])
                grid = {"time": [calendar.time_label(s) for s in slots]}
                for d in inst.doctors:
                    col = []
                    for s in slots:
                        hit = who_at(d.id, s, after)
                        if hit:
                            patient, bid = hit
                            if after:
                                mark = "🟢 " if bid in moved_ids else ""
                            else:
                                mark = "🔴 " if bid in moved_ids else ""
                            col.append(f"{mark}{patient}")
                        elif s not in d.available_slots:
                            col.append("— off —")
                        elif after and d.id == out_doc and s in calendar.slots_on_days(didxs):
                            col.append("⛔ out")
                        else:
                            col.append("")
                    grid[f"{d.name}"] = col
                return pd.DataFrame(grid)

            # show outage days plus the days patients were moved TO (cap at 4 extra)
            spd = inst.calendar.slots_per_day
            dest_days = sorted({nv.slot // spd for nv in new_by_id.values()} - set(didxs))
            extra = dest_days[:4]
            show_days = sorted(set(didxs) | set(extra))
            st.markdown("**Where the patients sit — before vs after** "
                        "(🔴 moves away, 🟢 lands here, ⛔ doctor out)")
            if len(dest_days) > 4:
                st.caption(f"Also moved to {len(dest_days) - 4} further day(s) not shown; the moves table above lists every destination.")
            for d_idx in show_days:
                tag = " (outage day)" if d_idx in didxs else " (destination day)"
                st.caption(calendar.date_of(d_idx * spd).strftime("%A %d %b %Y") + tag)
                bc, ac = st.columns(2)
                bc.markdown("*before*")
                bc.dataframe(day_grid(d_idx, after=False), width="stretch", hide_index=True)
                ac.markdown("*after re-planning*")
                ac.dataframe(day_grid(d_idx, after=True), width="stretch", hide_index=True)


# ---------------------------------------------------------------- calendar view
with tab_cal:
    cal = get_calendar()
    inst = cal.instance
    calendar = inst.calendar
    st.subheader("The clinic calendar")
    capacity = sum(len(d.available_slots) for d in inst.doctors)
    c1, c2, c3 = st.columns(3)
    c1.metric("Fixed appointments", len(cal.fixed))
    c2.metric("Horizon", f"{calendar.weeks} weeks × {calendar.slots_per_day} slots/day")
    c3.metric("Fill of doctor capacity", f"{len(cal.fixed)/capacity*100:.0f}%")
    cw, cd = st.columns(2)
    week_v = cw.slider("Week", 1, calendar.weeks, 2, key="week_view")
    day_v = cd.selectbox("Day", WEEKDAYS, index=0, key="day_view")
    d_idx = day_index(week_v, WEEKDAYS.index(day_v))
    slots = calendar.slots_on_days([d_idx])
    grid = {"time": [calendar.time_label(s) for s in slots]}
    for doc in inst.doctors:
        col = []
        for s in slots:
            who = next((b for b in cal.fixed.values() if b.doctor == doc.id and b.slot == s), None)
            if who:
                col.append(f"{who.patient} ({who.specialty[:4]}.)")
            elif s not in doc.available_slots:
                col.append("— off —")
            else:
                col.append("")
        grid[f"{doc.name} ({doc.specialty[:7]})"] = col
    st.dataframe(pd.DataFrame(grid), width="stretch", hide_index=True, height=600)
    st.caption("A real receptionist scans this by eye for every phone call. "
               "The CSP does the same scan in milliseconds — and never misses a clash.")


# ---------------------------------------------------------------- batch puzzle (original demo)
with tab_batch:
    with st.sidebar:
        st.header("1. Instance")
        st.markdown(
            "[⭐ Source code on GitHub](https://github.com/immanuvelprathap/ClinicFlow)"
        )
        source = st.radio("Source", ["Built-in case", "Upload JSON", "Random"])
        if source == "Built-in case":
            # Batch (single-day) cases only: files with "bookings" are multi-day
            # calendar instances for the incremental use case, not batch puzzles.
            files = [
                f for f in sorted(DATA.glob("*.json"))
                if "bookings" not in json.loads(f.read_text(encoding="utf-8"))
            ]
            choice = st.selectbox("Case", files, format_func=lambda p: p.stem)
            instance: Instance = load_instance(choice)
        elif source == "Upload JSON":
            up = st.file_uploader("instance.json", type="json")
            if not up:
                st.stop()
            instance = Instance.from_dict(json.load(up))
        else:
            n_a = st.slider("Appointments", 5, 60, 25)
            n_d = st.slider("Doctors", 2, 8, 5)
            n_r = st.slider("Rooms", 1, 6, 4)
            tight = st.slider("Tightness", 0.0, 1.0, 0.6)
            seed = st.number_input("Seed", 0, 9999, 1)
            instance = generate(n_a, n_d, n_r, 16, seed=int(seed), tightness=tight)
        st.header("2. Solver")
        chosen = st.multiselect("Compare", list(SOLVERS), default=["BT", "BT+MRV", "BT+MRV+FC"])
        time_limit = st.slider("Time limit per solver (s)", 1, 60, 10)
        run = st.button("Solve", type="primary", width="stretch")

    st.subheader(instance.name)
    if instance.description:
        st.write(instance.description)
    c1, c2, c3 = st.columns(3)
    c1.metric("Appointments (variables)", len(instance.appointments))
    c2.metric("Doctors × Rooms × Slots", f"{len(instance.doctors)} × {len(instance.rooms)} × {len(instance.slots)}")
    doms = build_domains(instance)
    c3.metric("Σ domain sizes", sum(len(d) for d in doms.values()))

    with st.expander("Inspect CSP: variables, domains, constraints"):
        st.markdown(
            "- **Variables**: one per appointment\n"
            "- **Domain**: (doctor, room, slot) triples satisfying specialty, equipment, doctor & patient availability\n"
            "- **Constraints**: no doctor / room / patient double-booked in a slot"
        )
        st.dataframe(pd.DataFrame(
            [{"appointment": a.id, "patient": a.patient, "specialty": a.specialty,
              "equipment": ", ".join(a.required_equipment), "domain size": len(doms[a.id])}
             for a in instance.appointments]), width="stretch", hide_index=True)

    if run:
        if not chosen:
            st.warning("Pick at least one solver.")
            st.stop()
        with st.spinner("Solving..."):
            st.session_state["results"] = {
                name: SOLVERS[name](instance, time_limit_s=float(time_limit), keep_trace=True) for name in chosen
            }
            st.session_state["results_for"] = instance.name

    results = st.session_state.get("results") if st.session_state.get("results_for") == instance.name else None
    if results:
        st.subheader("Solver comparison")
        df = pd.DataFrame([r.row() for r in results.values()])
        df["runtime_ms"] = (df.pop("runtime_s") * 1000).round(2)
        st.dataframe(df, width="stretch", hide_index=True)
        if len(results) > 1:
            st.bar_chart(df.set_index("solver")[["nodes", "backtracks"]])

        best_name = next((n for n, r in results.items() if r.solved), None)
        if best_name is None:
            st.error("No valid schedule exists for this instance (all solvers agree: infeasible).")
            empty = [k for k, d in doms.items() if not d]
            if empty:
                st.write("Appointments with **no legal option at all**:", ", ".join(empty))
            else:
                st.write("Every appointment has options individually, but they cannot all be satisfied together "
                         "(a clash between appointments). See the trace below for the dead end.")
        else:
            res = results[best_name]
            errs = validate_schedule(instance, res.assignment)
            st.subheader(f"Timetable ({best_name})")
            st.success("Independent validator: schedule is conflict-free" if not errs else f"Validator errors: {errs}")
            grid = timetable_grid(instance, res.assignment)
            st.dataframe(pd.DataFrame(grid[1:], columns=grid[0]), width="stretch", hide_index=True)
            st.download_button("Download schedule JSON",
                               json.dumps({k: v._asdict() for k, v in res.assignment.items()}, indent=2),
                               "schedule.json")

        with st.expander("Search trace (how the AI reasoned)"):
            for name, r in results.items():
                st.markdown(f"**{name}** — {len(r.trace)} steps")
                st.code("\n".join(r.trace[:400]) + ("\n..." if len(r.trace) > 400 else ""))
