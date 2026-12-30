import asyncio
import json
import logging
import re
import sqlite3
import sys
from dataclasses import replace
from datetime import datetime
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from app.config import load_settings
from app.database import (
    BANGLADESH_TIMEZONE,
    get_admin_notification_chats,
    get_logged_in_employee_id,
    find_whatsapp_employee,
    get_user_language,
    ingest_tt_records,
    initialize_database,
    mark_metro_tt_completed,
    mark_tt_sending,
    record_employee_chat_history,
    save_whatsapp_message,
    set_tt_recharge_employee,
    update_tt_from_activity,
)
from app.keyboards import keyboard
from app.tt_parser import format_tt_notification, parse_tt_message
from app.tt_extractor import extract_message, is_explicit_completion
from app.tt_reporting import generate_tt_tracker
from app.localization import translate_markup, translate_text


logger = logging.getLogger("operation.tt_worker")
TT_INTENT_PATTERN = re.compile(
    r"\b(?:TT|PGR|PGA|trouble\s*ticket|send|sending|team|request|need|"
    r"site|fault|issue|problem|down|off|outage|visit|deploy|repair)\b|"
    r"(?:সাইট|টিম|পাঠান|পাঠাই|সমস্যা|নষ্ট|বন্ধ|মেরামত)",
    re.IGNORECASE,
)


def _required_text(payload: dict[str, Any], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} অবশ্যই non-empty text হতে হবে।")
    return value.strip()


def _arrival_timestamp(value: str, event_timestamp: str) -> str | None:
    if not value:
        return None
    event_at = datetime.fromisoformat(event_timestamp.replace("Z", "+00:00"))
    if event_at.tzinfo is None:
        event_at = event_at.replace(tzinfo=BANGLADESH_TIMEZONE)
    local_event = event_at.astimezone(BANGLADESH_TIMEZONE)
    if re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", value.strip()):
        parsed_time = datetime.strptime(
            value.strip(),
            "%H:%M:%S" if value.count(":") == 2 else "%H:%M",
        ).time()
        return datetime.combine(
            local_event.date(),
            parsed_time,
            tzinfo=BANGLADESH_TIMEZONE,
        ).isoformat()
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BANGLADESH_TIMEZONE)
    return parsed.astimezone(BANGLADESH_TIMEZONE).isoformat()


async def _notify_admins(text: str, chat_ids: list[int], token: str) -> list[int]:
    failed_chat_ids: list[int] = []
    async with Bot(token=token) as bot:
        for chat_id in chat_ids:
            try:
                language = get_user_language(chat_id)
                notification_text = translate_text(text, language)
                sent = await bot.send_message(
                    chat_id=chat_id,
                    text=notification_text,
                    reply_markup=translate_markup(keyboard(), language),
                )
                try:
                    employee_id = get_logged_in_employee_id(chat_id)
                    if employee_id:
                        record_employee_chat_history(
                            employee_id, chat_id, sent.message_id, "output", notification_text
                        )
                except sqlite3.Error:
                    logger.exception("Could not store employee TT notification history.")
            except TelegramAPIError:
                logger.exception("Telegram Admin notification failed for a chat.")
                failed_chat_ids.append(chat_id)
    return failed_chat_ids


async def main() -> int:
    payload = json.load(sys.stdin)
    if not isinstance(payload, dict):
        raise ValueError("Bridge input JSON object হতে হবে।")
    try:  # সব গ্রুপের মেসেজ থেকে সাইট ট্র্যাকিং
        from app.events import record
        record(payload)
    except Exception:
        logger.exception("Site event tracking failed")

    text = _required_text(payload, "text")
    source_chat_id = _required_text(payload, "source_chat_id")
    source_message_id = _required_text(payload, "source_message_id")
    source_sender_id = _required_text(payload, "source_sender_id")
    sender_name = _required_text(payload, "sender_name")
    source_sender_phone = str(payload.get("source_sender_phone") or "")
    source_group_name = _required_text(payload, "source_group_name")
    received_at = _required_text(payload, "received_at")
    source_group_role = str(payload.get("source_group_role") or "legacy")
    initialize_database()
    employee = (
        find_whatsapp_employee(
            source_sender_id,
            source_sender_phone,
            sender_name,
        )
        if source_group_role == "recharge"
        else None
    )
    if employee:
        sender_name = employee["full_name"]
    records = parse_tt_message(
        text,
        source_chat_id=source_chat_id,
        source_message_id=source_message_id,
        source_sender_id=source_sender_id,
        sender_name=sender_name,
        source_group_name=source_group_name,
        received_at=received_at,
        source_group_role=source_group_role,
        force_tt=True,
    )
    site_codes = [record.site_code for record in records]
    chat_type = str(payload.get("chat_type") or "group")
    is_direct = chat_type == "direct"
    is_relevant = bool(site_codes or TT_INTENT_PATTERN.search(text))
    if is_direct and not is_relevant:
        print(json.dumps({"status": "ignored", "inserted": 0}), flush=True)
        return 0

    extraction, provider = extract_message(text, site_codes) if is_relevant else ({}, None)
    save_whatsapp_message(
        source_chat_id=source_chat_id,
        source_message_id=source_message_id,
        chat_type=chat_type,
        source_group_role=source_group_role,
        source_group_name=source_group_name,
        source_sender_id=source_sender_id,
        sender_name=sender_name,
        received_at=received_at,
        message_text=text,
        site_codes=site_codes,
        extracted=extraction,
        extraction_provider=provider,
        is_relevant=is_relevant,
    )

    if source_group_role == "bl" and re.search(r"\bsending\b", text, re.IGNORECASE):
        is_new, matched = mark_tt_sending(
            source_chat_id,
            source_message_id,
            site_codes,
            received_at,
            sender_name,
        )
        if is_new:
            parsed_time = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
            if parsed_time.tzinfo is None:
                parsed_time = parsed_time.replace(tzinfo=BANGLADESH_TIMEZONE)
            generate_tt_tracker(
                parsed_time.astimezone(BANGLADESH_TIMEZONE).date()
            )
        print(
            json.dumps(
                {
                    "status": "sending" if is_new else "duplicate",
                    "matched": matched,
                    "site_codes": site_codes,
                    "provider": provider,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 0

    is_completion = is_explicit_completion(text, extraction.get("completed", False))
    if source_group_role == "daily":
        activity_codes = site_codes
        for code in activity_codes:
            update_tt_from_activity(
                code,
                received_at,
                arrival_at=_arrival_timestamp(
                    extraction.get("arrival_time") or "",
                    received_at,
                ),
                activity=extraction.get("activity") or text[:1000],
                activity_employee_name=extraction.get("employee") or None,
            )
        if is_completion and activity_codes:
            mark_metro_tt_completed(
                source_chat_id,
                source_message_id,
                activity_codes,
                received_at,
                sender_name,
            )
        if activity_codes and (is_completion or extraction.get("activity")):
            parsed_time = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
            if parsed_time.tzinfo is None:
                parsed_time = parsed_time.replace(tzinfo=BANGLADESH_TIMEZONE)
            generate_tt_tracker(
                parsed_time.astimezone(BANGLADESH_TIMEZONE).date()
            )
        print(
            json.dumps(
                {
                    "status": "activity_saved",
                    "site_codes": activity_codes,
                    "completed": is_completion,
                    "provider": provider,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 0

    if not records or not (
        source_group_role in {"bl", "metro", "legacy", "recharge"}
        or TT_INTENT_PATTERN.search(text)
        or extraction.get("issue")
    ):
        print(
            json.dumps(
                {
                    "status": "message_saved",
                    "inserted": 0,
                    "site_codes": site_codes,
                    "provider": provider,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 0

    enriched_records = [
        replace(
            record,
            work_type=(
                "Recharge"
                if source_group_role == "recharge"
                else extraction.get("tt_type") or record.work_type
            ),
            issue=extraction.get("issue") or record.issue,
        )
        for record in records
    ]
    inserted = ingest_tt_records(enriched_records)
    if source_group_role == "recharge" and employee:
        set_tt_recharge_employee(
            source_chat_id,
            source_message_id,
            site_codes,
            employee["employee_id"],
            employee["full_name"],
        )
    received_time = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
    if received_time.tzinfo is None:
        received_time = received_time.replace(tzinfo=BANGLADESH_TIMEZONE)
    try:
        generate_tt_tracker(received_time.astimezone(BANGLADESH_TIMEZONE).date())
    except Exception:  # template না থাকলেও Admin notification যাবে
        logger.warning("TT tracker template unavailable", exc_info=True)

    if not inserted:
        print(
            json.dumps(
                {
                    "status": "duplicate",
                    "inserted": 0,
                    "site_codes": site_codes,
                    "provider": provider,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 0

    chat_ids = get_admin_notification_chats()
    if not chat_ids:
        logger.warning(
            "TT saved but no Admin notification chats are registered; "
            "log in to the Telegram bot as Admin."
        )
        print(
            json.dumps(
                {
                    "status": "saved_without_admin_recipient",
                    "inserted": len(inserted),
                    "site_codes": [record.site_code for record in inserted],
                    "provider": provider,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 0

    settings = load_settings()
    failures = await _notify_admins(
        format_tt_notification(inserted),
        chat_ids,
        settings.bot_token,
    )
    if failures:
        print(
            json.dumps(
                {
                    "status": "notification_failed",
                    "inserted": len(inserted),
                    "failed_recipients": len(failures),
                    "site_codes": [record.site_code for record in inserted],
                    "provider": provider,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 1

    print(
        json.dumps(
            {
                "status": "notified",
                "inserted": len(inserted),
                "site_codes": [record.site_code for record in inserted],
                "admins_notified": len(chat_ids),
                "provider": provider,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    try:
        raise SystemExit(asyncio.run(main()))
    except json.JSONDecodeError as error:
        logger.error("Bridge input JSON is invalid: %s", error)
        raise SystemExit(2) from error
    except ValueError as error:
        logger.error("%s", error)
        raise SystemExit(2) from error
