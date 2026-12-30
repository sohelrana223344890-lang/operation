"""data_seed/employees.csv থেকে Employee ID বসানো। আগে থাকা বা বাদ দেওয়া ID বদলায় না।"""
import csv
from contextlib import closing
from pathlib import Path

from app.database import connect

SEED = Path(__file__).resolve().parents[1] / "data_seed" / "employees.csv"


def seed_employees(path: Path = SEED) -> int:
    if not path.is_file():
        return 0
    with path.open(encoding="utf-8-sig", newline="") as file:
        people = [(r["employee_id"].strip(), r["full_name"].strip()) for r in csv.DictReader(file)]
    added = 0
    with closing(connect()) as db, db:
        for employee_id, name in people:
            if employee_id and name:
                added += db.execute("INSERT OR IGNORE INTO employees (employee_id, full_name)"
                                    " VALUES (?, ?)", (employee_id, name)).rowcount
    return added
