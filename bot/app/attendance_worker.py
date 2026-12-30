import json
import logging
import re
import sys
from typing import Any

from app.database import get_active_employees, initialize_database, record_attendance


logger = logging.getLogger("operation.attendance_worker")


def required_text(payload: dict[str, Any], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} অবশ্যই non-empty text হতে হবে।")
    return value.strip()


def matched_employees(text: str) -> list[tuple[str, str]]:
    employees = get_active_employees()
    matches = []
    for employee in employees:
        identifiers = (employee["employee_id"], employee["full_name"])
        if any(
            re.search(rf"(?<!\w){re.escape(identifier)}(?!\w)", text, re.IGNORECASE)
            for identifier in identifiers
            if identifier
        ):
            matches.append((employee["employee_id"], employee["full_name"]))
    return matches


def main() -> int:
    payload = json.load(sys.stdin)
    if not isinstance(payload, dict):
        raise ValueError("Bridge input JSON object হতে হবে।")
    text = required_text(payload, "text")
    received_at = required_text(payload, "received_at")
    initialize_database()

    employees = matched_employees(text)
    if not employees:
        print(json.dumps({"status": "ignored", "employees": []}), flush=True)
        return 0

    recorded = [
        name
        for employee_id, name in employees
        if record_attendance(employee_id, "whatsapp", received_at)
    ]
    print(
        json.dumps(
            {
                "status": "saved" if recorded else "duplicate",
                "employees": recorded,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    try:
        raise SystemExit(main())
    except (json.JSONDecodeError, ValueError) as error:
        logger.error("%s", error)
        raise SystemExit(2) from error
