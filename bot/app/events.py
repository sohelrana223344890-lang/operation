"""সব গ্রুপের মেসেজ থেকে সাইট কোডের ঘটনা ট্র্যাক। মেসেজে যা নাই তা ফাঁকা থাকে।"""
import json
import logging
import os
import re
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font

from app.config import gemini_model
from app.database import BANGLADESH_TIMEZONE, connect

EVENTS = ("tt", "cancel", "moving", "site_in", "work_done", "site_out")
SITE = re.compile(r"\bC(?:TG|G[A-Z]{2,6})[ _\-]*(?:[A-Z]{1,2}[ _\-]*)?\d{1,5}\b", re.I)
# CTG ছাড়া লেখা কোড: 0074 বা X0077 / B_0356
BARE = re.compile(r"(?<![\w+])(?<!\d[.:/\-])(?:[A-Z]_?\d{4}|0\d{3})(?!\w|[.:/\-]\d)", re.I)
RULES = (
    ("cancel", r"cancel|বাতিল"),
    ("site_out", r"site\s*(cross|out)|সাইট\s*(থেকে|থাইকা)\s*(বের|বাইর)"),
    ("work_done", r"work\s*(is\s*)?(done|ok|complete)|কাজ\s*(ok|শেষ|ওকে|কমপ্লিট|সম্পন্ন)"),
    ("site_in", r"site\s*in|reached|সাইটে\s*(ঢুক|পৌঁছ)"),
    ("moving", r"\bmov(e|ing)\b|on\s*the\s*way|মুভ|রওনা"),
    ("tt", r"\bTT\b|\bPG\b|\bdown\b|\bfault\b|\balarm\b|টিটি"),
)


def ensure_table() -> None:
    with closing(connect()) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS site_events (id INTEGER PRIMARY KEY, message_key TEXT,"
            " code TEXT, event TEXT, at TEXT, group_name TEXT, role TEXT, sender TEXT,"
            " sender_id TEXT, vehicle TEXT, source TEXT, UNIQUE(message_key, code, event))")


def code_key(text: str) -> str:
    compact = re.sub(r"[ _\-]", "", text.upper())
    match = re.fullmatch(r"CTG[A-Z]{0,2}(\d+)", compact)
    return f"CTG{int(match.group(1)):04d}" if match else compact


def by_rules(text: str, codes: list[str]) -> list[dict]:
    found = [name for name, pattern in RULES if re.search(pattern, text, re.I)]
    if len(found) > 1 and "tt" in found:
        found.remove("tt")
    return [{"site": c, "event": e, "vehicle": ""} for c in codes for e in found]


def by_gemini(text: str, codes: list[str]) -> list[dict]:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    model = gemini_model()
    prompt = (
        "Telecom field-team WhatsApp message (Bangla/English/Banglish). For the listed site codes "
        f"report only events the message clearly states. Events: {', '.join(EVENTS)}. "
        "tt = a new trouble ticket is given. Never guess. vehicle = vehicle number if written, "
        'else "". JSON only: {"events":[{"site":"","event":"","vehicle":""}]}\n'
        f"Site codes: {codes}\nMessage: {text[:2000]}")
    request = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                         "generationConfig": {"responseMimeType": "application/json",
                                              "temperature": 0}}).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    with urllib.request.urlopen(request, timeout=20) as response:
        answer = json.load(response)["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(answer)["events"]


def site_codes(text: str) -> list[str]:
    codes = [code_key(m.group(0)) for m in SITE.finditer(text)]
    # ভুল ধরা এড়াতে: কাজের শব্দ থাকতে হবে, আর কোডটা Excel-এ থাকতে হবে
    bare = BARE.findall(SITE.sub(" ", text))
    if bare and any(re.search(pattern, text, re.I) for _, pattern in RULES):
        from app import sitebook
        codes += [code_key(f"CTG_{token}") for token in bare if sitebook.search(token)]
    return list(dict.fromkeys(codes))


def record(payload: dict) -> int:
    text = payload.get("text") or ""
    codes, from_reply = site_codes(text), False
    if not codes:
        # reply-তে কোড না থাকলে quoted মেসেজে ঠিক একটা কোড থাকলেই ধরা হয়
        quoted = site_codes(payload.get("quoted_text") or "")
        codes, from_reply = (quoted, True) if len(quoted) == 1 else ([], False)
    if not codes:
        return 0
    ensure_table()
    source, items = "rule", None
    if os.getenv("GEMINI_API_KEY", "").strip():
        try:
            prompt_text = f"(This is a reply about site {codes[0]}) {text}" if from_reply else text
            items, source = by_gemini(prompt_text, codes), "ai"
        except Exception as error:  # AI বন্ধ থাকলেও ট্র্যাকিং চলবে
            logging.warning("Gemini failed, using rules: %s", type(error).__name__)
    if items is None:
        items = by_rules(text, codes)
    saved = 0
    with closing(connect()) as db, db:
        for item in items:
            code = code_key(str(item.get("site", "")))
            if code not in codes or item.get("event") not in EVENTS:
                continue
            if from_reply and item["event"] == "tt":  # reply থেকে নতুন TT ধরা হয় না
                continue
            saved += db.execute(
                "INSERT OR IGNORE INTO site_events (message_key, code, event, at, group_name,"
                " role, sender, sender_id, vehicle, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (f"{payload.get('source_chat_id')}:{payload.get('source_message_id')}", code,
                 item["event"], payload.get("received_at"), payload.get("source_group_name"),
                 payload.get("source_group_role"), payload.get("sender_name"),
                 payload.get("source_sender_id"), str(item.get("vehicle") or ""), source)).rowcount
    return saved


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=BANGLADESH_TIMEZONE)


def episodes() -> list[dict]:
    ensure_table()
    with closing(connect()) as db:
        data = [dict(r) for r in db.execute("SELECT * FROM site_events")]
    data.sort(key=lambda r: (r["code"], _time(r["at"])))
    result, current = [], {}
    for event in data:
        code, kind, at = event["code"], event["event"], _time(event["at"])
        item = current.get(code)
        closed = item and (item.get("cancel") or item.get("work_done") or item.get("site_out"))
        if item is None or (kind == "tt" and closed) or at - item["last"] > timedelta(hours=24):
            item = {"code": code, "start": at, "group": event["group_name"], "vehicle": "",
                    "mover": "", "mover_id": "", "metro": None}
            current[code] = item
            result.append(item)
        item["last"] = at
        item.setdefault(kind, at)
        if event["role"] == "metro" and not item["metro"]:
            item["metro"] = at
        if event["vehicle"]:
            item["vehicle"] = event["vehicle"]
        if kind == "moving":
            item["mover"], item["mover_id"] = event["sender"], event["sender_id"]
    return result


def state(item: dict) -> str:
    for key, label in (("cancel", "Cancel"), ("site_out", "Site out"), ("work_done", "Work done"),
                       ("site_in", "Site-এ আছে"), ("moving", "Moving")):
        if item.get(key):
            return label
    return "Pending"


def stats(now: datetime | None = None) -> dict:
    now = now or datetime.now(BANGLADESH_TIMEZONE)
    today = now.astimezone(BANGLADESH_TIMEZONE).date()
    items = [i for i in episodes()
             if i["last"].astimezone(BANGLADESH_TIMEZONE).date() == today
             or (state(i) not in ("Cancel", "Site out", "Work done")
                 and now - i["last"] < timedelta(hours=24))]
    # মূল হিসাব GPI Metro Operation গ্রুপ থেকে; metro গ্রুপ সেট না থাকলে সব গ্রুপ।
    if os.getenv("GROUP_GPI_METRO_OPERATION", "").strip():
        items = [i for i in items if i["metro"]]
    try:
        limit = timedelta(hours=float(os.getenv("SLA_HOURS", "")))
    except ValueError:
        limit = None
    failed = None if limit is None else sum(
        1 for i in items if i.get("tt") and not i.get("cancel")
        and (i.get("work_done") or i.get("site_out") or now) - i["tt"] > limit)
    return {
        "items": items,
        "received": sum(1 for i in items if i.get("tt")),
        "pending": sum(1 for i in items if state(i) == "Pending"),
        "moving": [i for i in items if state(i) == "Moving"],
        "cancel": sum(1 for i in items if state(i) == "Cancel"),
        "done": sum(1 for i in items if state(i) in ("Work done", "Site out")),
        "vehicles": sorted({i["vehicle"] for i in items if i["vehicle"]}),
        "sla_failed": failed,
    }


def export_xlsx() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Site Tracking"
    columns = (("tt", "TT সময়"), ("metro", "Metro গ্রুপে"), ("cancel", "Cancel"),
               ("moving", "Moving"), ("site_in", "Site in"), ("work_done", "Work done"),
               ("site_out", "Site out"))
    sheet.append(["Site", "প্রথম গ্রুপ", *[t for _, t in columns], "Moving জানাইছে", "গাড়ি", "অবস্থা"])
    for item in sorted(episodes(), key=lambda i: i["start"]):
        times = [item[k].astimezone(BANGLADESH_TIMEZONE).strftime("%d-%m-%Y %H:%M")
                 if item.get(k) else "" for k, _ in columns]
        sheet.append([item["code"], item["group"], *times, item["mover"], item["vehicle"], state(item)])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        sheet.column_dimensions[cell.column_letter].width = 18
    # মেসেজের লেখা যেন Excel formula না হয়
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            if str(cell.value or "").startswith("="):
                cell.data_type = "s"
    sheet.freeze_panes = "B2"
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()
