"""Regenerate the medium/large instances deterministically."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from clinicflow.generator import generate  # noqa: E402
from clinicflow.models import save_instance  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data"

if __name__ == "__main__":
    import json

    from clinicflow.calendar_generator import calendar_to_dict, generate_calendar

    save_instance(generate(20, 5, 4, 16, seed=1, tightness=0.5, name="medium_case"), DATA / "medium_case.json")
    save_instance(generate(40, 6, 5, 16, seed=7, tightness=0.5, name="large_case"), DATA / "large_case.json")
    cal = generate_calendar(weeks=12, slots_per_day=16, n_doctors=6, n_rooms=4, fill=0.65, seed=11)
    d = calendar_to_dict(cal)
    d["name"] = "BernCare 3-month calendar"
    d["description"] = ("Demo calendar for the incremental-booking use case: 12 weeks (Jan-Mar 2027), "
                        "6 doctors, 4 rooms, ~65% pre-booked, as reception would see it mid-morning.")
    with open(DATA / "calendar_demo.json", "w", encoding="utf-8") as fh:
        json.dump(d, fh, indent=1)
    print("wrote medium_case.json, large_case.json, calendar_demo.json")
