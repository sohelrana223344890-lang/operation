import re
from dataclasses import dataclass
from typing import Sequence


PGR_PATTERN = re.compile(r"\b(?:PGR|PG\s*RUNNING|PGA)\b", re.IGNORECASE)
SITE_CODE_PATTERN = re.compile(
    r"(?<![A-Z0-9])"
    r"(?:"
    r"(?P<ctg>CTG(?:[_\-\s]*[XYZMSB])?(?:[_\-\s]*)(?P<ctg_number>\d+))"
    r"|(?P<regional>CG[A-Z]{2,12}[_\-\s]*(?P<regional_number>\d+))"
    r")"
    r"(?![A-Z0-9])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedTT:
    source_chat_id: str
    source_message_id: str
    source_sender_id: str
    sender_name: str
    source_group_name: str
    site_code: str
    work_type: str
    received_at: str
    source_group_role: str = "legacy"
    issue: str = ""


def parse_tt_message(
    text: str,
    *,
    source_chat_id: str,
    source_message_id: str,
    source_sender_id: str,
    sender_name: str,
    source_group_name: str,
    received_at: str,
    source_group_role: str = "legacy",
    force_tt: bool = False,
) -> list[ParsedTT]:
    """PGR WhatsApp message থেকে প্রতিটি CTG site-এর আলাদা TT তৈরি করুন।"""
    has_tt_marker = PGR_PATTERN.search(text) or re.search(
        r"\b(?:TT|task|কাজ|trouble\s+ticket)\b", text, re.IGNORECASE
    )
    if not has_tt_marker and not force_tt:
        return []

    site_codes: list[str] = []
    for match in SITE_CODE_PATTERN.finditer(text):
        if match.group("ctg"):
            site_code = f"CTG{match.group('ctg_number')}"
        else:
            prefix = re.sub(r"[\s_-]", "", match.group("regional") or "").upper()
            number = match.group("regional_number")
            site_code = re.sub(r"\d+$", "", prefix) + number
        if site_code not in site_codes:
            site_codes.append(site_code)

    if re.search(r"\b(?:PGR|PG\s*RUNNING)\b", text, re.IGNORECASE):
        work_type = "PG Running"
    elif re.search(r"\bPGA\b", text, re.IGNORECASE):
        work_type = "PGA"
    else:
        work_type = "TT"

    return [
        ParsedTT(
            source_chat_id=source_chat_id,
            source_message_id=source_message_id,
            source_sender_id=source_sender_id,
            sender_name=sender_name,
            source_group_name=source_group_name,
            site_code=site_code,
            work_type=work_type,
            received_at=received_at,
            source_group_role=source_group_role,
            issue=text[:4000],
        )
        for site_code in site_codes
    ]


def format_tt_notification(records: Sequence[ParsedTT]) -> str:
    """নতুন TT-গুলোর জন্য Admin-কে পাঠানোর Telegram বার্তা তৈরি করুন।"""
    if not records:
        raise ValueError("নোটিফিকেশনের জন্য অন্তত একটি নতুন TT প্রয়োজন।")
    first = records[0]
    sites = ", ".join(record.site_code for record in records)
    return (
        "🆕 নতুন TT এসেছে\n"
        f"সাইট: {sites}\n"
        f"কাজ: {first.work_type}\n"
        f"প্রেরক: {first.sender_name or first.source_sender_id}\n"
        f"গ্রুপ: {first.source_group_name or first.source_chat_id}\n"
        f"সময়: {first.received_at}"
    )
