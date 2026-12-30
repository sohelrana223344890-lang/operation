import json
import logging
import re
import sys
from datetime import datetime
from typing import Any

from app.database import (
    BANGLADESH_TIMEZONE,
    initialize_database,
    mark_metro_tt_completed,
    mark_tt_sending,
)
from app.tt_parser import parse_tt_message
from app.tt_reporting import generate_tt_tracker


logger = logging.getLogger("operation.tt_tracking_worker")
COMPLETION_PATTERN = re.compile(
    r"\b(?:done|completed|complete|finished)\b", re.IGNORECASE
)


def _required_text(payload: dict[str, Any], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} অবশ্যই non-empty text হতে হবে।")
    return value.strip()


def _event_codes(payload: dict[str, Any]) -> list[str]:
    records = parse_tt_message(
        _required_text(payload, "text"),
        source_chat_id=_required_text(payload, "source_chat_id"),
        source_message_id=_required_text(payload, "source_message_id"),
        source_sender_id=_required_text(payload, "source_sender_id"),
        sender_name=_required_text(payload, "sender_name"),
        source_group_name=_required_text(payload, "source_group_name"),
        received_at=_required_text(payload, "received_at"),
        force_tt=True,
    )
    return [record.site_code for record in records]


def _report_date(timestamp: str):
    parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BANGLADESH_TIMEZONE)
    return parsed.astimezone(BANGLADESH_TIMEZONE).date()


def main() -> int:
    payload = json.load(sys.stdin)
    if not isinstance(payload, dict):
        raise ValueError("Bridge input JSON object হতে হবে।")
    event_type = _required_text(payload, "event_type")
    text = _required_text(payload, "text")
    source_chat_id = _required_text(payload, "source_chat_id")
    source_message_id = _required_text(payload, "source_message_id")
    received_at = _required_text(payload, "received_at")
    initialize_database()
    codes = _event_codes(payload)

    if event_type == "sending":
        if not re.search(r"\bsending\b", text, re.IGNORECASE):
            raise ValueError("Sending event-এর message-এ Sending শব্দ থাকতে হবে।")
        is_new, matched = mark_tt_sending(
            source_chat_id, source_message_id, codes, received_at
        )
    elif event_type == "completion":
        if not COMPLETION_PATTERN.search(text):
            raise ValueError("Completion message-এ স্বীকৃত কাজ-শেষের শব্দ নেই।")
        is_new, matched = mark_metro_tt_completed(
            source_chat_id,
            source_message_id,
            codes,
            received_at,
            str(payload.get("sender_name") or ""),
        )
    else:
        raise ValueError("event_type sending অথবা completion হতে হবে।")

    if is_new:
        output = generate_tt_tracker(_report_date(received_at))
    else:
        output = None
    print(
        json.dumps(
            {
                "status": "saved" if is_new else "duplicate",
                "event_type": event_type,
                "matched": matched,
                "site_codes": codes,
                "tracker": str(output) if output else None,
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
    except json.JSONDecodeError as error:
        logger.error("Bridge input JSON is invalid: %s", error)
        raise SystemExit(2) from error
    except ValueError as error:
        logger.error("%s", error)
        raise SystemExit(2) from error
