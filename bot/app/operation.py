"""লগইন, সার্চ, সাইট/চাবি এডিট, Monitor, WhatsApp। পুরনো handler-এর আগে register হয়।"""
import asyncio
import logging
import os
import secrets
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram import F
from aiogram.dispatcher.middlewares.base import BaseMiddleware
from aiogram.exceptions import TelegramAPIError
from aiogram.methods import DeleteMessage
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (BufferedInputFile, CallbackQuery, FSInputFile,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message)

from app import ai_chat, events, routing, sitebook, wa_bridge
from app.database import (BANGLADESH_TIMEZONE, connect, get_employee, get_live_employees,
                          get_employee_chat_history, get_employee_chat_message_ids,
                          get_office_location, get_user_language,
                          record_employee_chat_history,
                          register_admin_notification_chat)
from app.keyboards import (
    employee_admin_keyboard,
    keyboard,
    master_admin_keyboard,
    normal_admin_keyboard,
)


class Op(StatesGroup):
    emp_id = State()
    password = State()
    master_password = State()
    site = State()
    key = State()
    add = State()
    edit_code = State()
    edit_field = State()
    edit_value = State()
    upload = State()
    delete_code = State()
    ai = State()


class EmployeeHistoryMiddleware(BaseMiddleware):
    def __init__(self, employee_ids: dict[int, str]):
        self.employee_ids = employee_ids

    async def __call__(self, handler, event, data):
        if isinstance(event, Message) and event.chat.type == "private" and event.from_user:
            employee_id = self.employee_ids.get(event.from_user.id)
            state = data.get("state")
            state_name = await state.get_state() if state else None
            if employee_id and state_name not in {Op.password.state, Op.master_password.state}:
                content = event.text or event.caption or f"[{event.content_type}]"
                try:
                    record_employee_chat_history(
                        employee_id,
                        event.chat.id,
                        event.message_id,
                        "input",
                        content,
                    )
                except sqlite3.Error:
                    logging.exception("Could not store employee chat input.")
        return await handler(event, data)


def employee_menu():
    return keyboard(("📍 সাইট সার্চ", "🧾 History"), ("🚪 Logout",))


def new_user_menu():
    return keyboard(("📍 সাইট সার্চ",), ("🚪 Logout",))


def admin_menu():
    return keyboard(("📍 সাইট",), ("📊 Monitor",),
                    ("🛠 ON-CALL", "🔐 Master Admin"), ("👷 Employee",),
                    ("🤖 AI Chat",), ("🧾 History", "🚪 Logout"))


ADD_STEPS = (("code", "সাইট কোড লিখুন (যেমন CTG_X0077):"), ("name", "জায়গার নাম (না থাকলে -):"),
             ("address", "ঠিকানা:"), ("latlong", "Lat-Long (যেমন 22.3569, 91.7832):"),
             ("profile", "চাবির নম্বর / KEY Profile (না থাকলে -):"),
             ("board", "চাবির বোর্ড লোকেশন (না থাকলে -):"))
FIELDS = {"সাইট কোড": "code", "জায়গার নাম": "name", "ঠিকানা": "address", "Lat-Long": "latlong",
          "থানা": "thana", "চাবির নম্বর": "profile", "বোর্ড লোকেশন": "board"}
WA_ONLY = {"📋 TT Tracker", "📋 আজকের TT", "🔍 সাইট কোড দিয়া খোঁজো", "🧭 Movement", "📋 কাজের তথ্য",
           "📥 TT Tracker ডাউনলোড", "➕ TT ম্যানুয়াল যোগ"}
WA_COMMANDS = {"tt", "ttsite", "ttstatus", "ttexport", "ttdownload", "ttmanual"}
MENU_TEXT = WA_ONLY | {
    "🤖 AI Chat", "📍 সাইট", "📍 সাইট সার্চ", "🗝 চাবি", "📊 Monitor", "📥 Site Database ডাউনলোড", "🚪 Logout",
    "🧾 History", "⬅️ Back", "🏠 Home", "🛠 ON-CALL", "🛠 Normal Admin", "🔐 Master Admin", "👷 Employee",
    "👥 Employee তালিকা",
    "📋 Attendance", "👑 Admin", "👷 Employee", "📱 WhatsApp Connect", "📶 WhatsApp Status",
    "⛔ WhatsApp বন্ধ", "📊 Excel আপলোড", "➕ সাইট কোড যোগ", "✏️ সাইট কোড এডিট", "🗑 সাইট delete", "➕ চাবি যোগ",
    "✏️ চাবি এডিট", "📍 সাইট কোড পরিচালনা", "🗝 চাবি পরিচালনা", "👷 Employee Live",
    "👷 Employee পরিচালনা", "🏢 অফিসের অবস্থান", "🔑 পাসওয়ার্ড পরিবর্তন", "🌐 Language"}


def command_of(message) -> str:
    text = message.text or ""
    return text.split()[0].split("@")[0][1:].lower() if text.startswith("/") and text.split() else ""


def maps_url(lat, lon) -> str:
    return f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"


def site_card(row: dict, admin: bool):
    r = sitebook.describe(row)
    has_map = r["lat"] is not None and r["lon"] is not None
    lines = [
        f"📍 সাইট কোড: {r['formal']}", f"🔢 মূল কোড: {r['main']}",
        f"🏠 জায়গা: {r['name'] or 'Excel-এ নাম নাই'}",
        f"🗺 ঠিকানা: {r['address'] or 'Excel-এ নাই'}",
        f"🏙 থানা/জেলা: {r['thana'] or 'তথ্য নাই'} / {r['district'] or 'তথ্য নাই'}",
        f"📌 Lat-Long: {r['lat']}, {r['lon']}" if has_map else "📌 Lat-Long: Excel-এ নাই",
        f"🗄 চাবির বোর্ড লোকেশন: {r['board'] or 'Excel-এ নাই'}",
        f"🔑 চাবির নম্বর: {(r['profile'] or 'Excel-এ নাই') if admin else 'Secret'}"]
    markup = None
    if has_map:
        lines.insert(6, f"🔗 {maps_url(r['lat'], r['lon'])}")
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text="🗺 Maps-এ খোলো", url=maps_url(r["lat"], r["lon"]))]])
    return "\n".join(lines), markup


def key_card(row: dict) -> str:
    r = sitebook.describe(row)
    return "\n".join([
        f"🗝 {r['formal']}  |  {r['main']}",
        f"🔑 KEY Profile: {r['profile'] or 'Excel-এ নাই'}",
        f"🗄 বোর্ড লোকেশন: {r['board'] or 'Excel-এ নাই'}",
        f"🚓 থানা: {r['thana'] or 'তথ্য নাই'}"])


def haversine(a, b, c, d) -> float:
    from math import asin, cos, radians, sin, sqrt
    a, b, c, d = map(radians, (a, b, c, d))
    return 12742 * asin(sqrt(sin((c - a) / 2) ** 2 + cos(a) * cos(c) * sin((d - b) / 2) ** 2))


def fresh(employee) -> bool:
    try:
        at = datetime.fromisoformat(employee["updated_at"].replace("Z", "+00:00"))
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    except (ValueError, AttributeError):
        return False
    return bool(employee["is_on_duty"]) and datetime.now(timezone.utc) - at < timedelta(minutes=30)


def find_mover(item, employees):
    """যে WhatsApp-এ moving জানাইছে তাকে employee প্রোফাইলের সাথে মিলানো।"""
    sender = (item["mover_id"] or "").strip()
    with closing(connect()) as db:
        row = db.execute("SELECT employee_id FROM employees WHERE active=1 AND (whatsapp_id=?"
                         " OR full_name=? COLLATE NOCASE) ORDER BY whatsapp_id=? DESC LIMIT 1",
                         (sender, item["mover"], sender)).fetchone()
    return next((e for e in employees if row and e["employee_id"] == row["employee_id"]), None)


def monitor_text() -> str:
    on = wa_bridge.connected()
    data = events.stats() if on else {"items": [], "received": 0, "pending": 0, "moving": [],
                                      "cancel": 0, "done": 0, "vehicles": [], "sla_failed": 0}
    employees = get_live_employees()
    movers = {i["mover_id"] or i["mover"] for i in data["moving"] if i["mover"]}
    moving_ids = {e["employee_id"] for i in data["moving"] if (e := find_mover(i, employees))}
    office = get_office_location()
    standby = sum(1 for e in employees if on and fresh(e) and e["employee_id"] not in moving_ids
                  and office and e["latitude"] is not None
                  and haversine(*office, e["latitude"], e["longitude"]) <= 0.3)
    places = []
    for item in data["items"]:
        if events.state(item) in ("Cancel", "Work done", "Site out"):
            continue
        rows = sitebook.search(item["code"])
        r = sitebook.describe(rows[0]) if rows else {}
        places.append(f"• {item['code']} — {r.get('thana') or r.get('address') or 'Excel-এ নাই'}"
                      f" — {events.state(item)} — গ্রুপ: {item['group'] or '-'}"
                      + (f" — যাচ্ছেন: {item['mover']}" if events.state(item) == "Moving" else ""))
    sla = data["sla_failed"]
    return "\n".join([
        "📊 MONITOR" + ("" if on else "  (❌ WhatsApp কানেক্ট নাই)"),
        "━━━━ TT ━━━━", f"📥 Receive: {data['received']}", f"⏳ পেন্ডিং: {data['pending']}",
        f"✅ সম্পন্ন: {data['done']}", f"🚫 Cancel: {data['cancel']}",
        "⏰ SLA fail: " + ("SLA_HOURS সেট করা নাই" if sla is None else str(sla)),
        "━━━━ Moving ━━━━", f"🚚 Moving TT: {len(data['moving'])}",
        f"👷 Moving Employee: {len(movers)}",
        "🏢 অফিসে standby: " + (str(standby) if office else "অফিস লোকেশন সেট করা নাই"),
        f"🚗 গাড়ি (মেসেজে লেখা): {len(data['vehicles'])}",
        "━━━━ কোথায় ━━━━", *(places[:25] or ["• কোনো চলমান TT নাই"]),
        f"🕒 {datetime.now(BANGLADESH_TIMEZONE):%d-%m-%Y %H:%M:%S}"])


def monitor_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🚚 Moving", callback_data="mon:moving"),
         InlineKeyboardButton(text="📥 Tracking Excel", callback_data="mon:excel")],
        [InlineKeyboardButton(text="⬅️ Back", callback_data="back"),
         InlineKeyboardButton(text="🏠 Home", callback_data="home")]])


def register(dp, bot, settings, roles, stacks, cleanup, employee_ids) -> None:
    sessions: dict[int, str] = {}
    failures: dict[int, list[float]] = {}
    monitors: dict[int, asyncio.Task] = {}
    bootstrap = {x.strip().lower() for x in os.getenv("ADMIN_EMPLOYEE_IDS", "").split(",") if x.strip()}
    with closing(connect()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS sessions (user_id INTEGER PRIMARY KEY,"
                   " employee_id TEXT, roles TEXT)")
        for row in db.execute("SELECT * FROM sessions"):
            sessions[row["user_id"]] = row["employee_id"]
            employee_ids[row["user_id"]] = row["employee_id"]
            roles[row["user_id"]] = set(row["roles"].split(","))
    dp.message.outer_middleware(EmployeeHistoryMiddleware(employee_ids))

    def persist(uid):
        with closing(connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO sessions VALUES (?,?,?)",
                       (uid, sessions[uid], ",".join(sorted(roles[uid]))))

    def drop(uid):
        sessions.pop(uid, None)
        employee_ids.pop(uid, None)
        roles.pop(uid, None)
        stacks.pop(uid, None)
        stop_monitor(uid)
        with closing(connect()) as db, db:
            db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            db.execute("DELETE FROM admin_notification_chats WHERE telegram_user_id=?", (uid,))

    def stop_monitor(uid):
        task = monitors.pop(uid, None)
        if task:
            task.cancel()

    def logged_in(uid) -> bool:
        employee_id = sessions.get(uid)
        if not employee_id:
            return False
        if "new" in roles.get(uid, set()):
            return employee_id == f"NEW-{uid}"
        if employee_id.lower() not in bootstrap and get_employee(employee_id) is None:
            drop(uid)  # বাদ দেওয়া employee-র session সাথে সাথে বাতিল
            return False
        return True

    def is_admin(uid):
        return "admin" in roles.get(uid, set())

    def is_new_user(uid):
        return "new" in roles.get(uid, set())

    def is_master(uid):
        return "master_admin" in roles.get(uid, set())

    async def ask_id(message, state):
        await state.clear()
        await state.set_state(Op.emp_id)
        await message.answer("🪪 আপনার Employee ID লিখুন:", reply_markup=keyboard())

    async def home(message, state, uid=None):
        uid = uid or message.from_user.id
        await state.clear()
        stop_monitor(uid)
        stacks[uid] = ["home"]
        menu = (
            admin_menu()
            if is_admin(uid)
            else new_user_menu()
            if is_new_user(uid)
            else employee_menu()
        )
        await message.answer("🏠 Home", reply_markup=menu)

    async def need_master(message, state):
        await state.clear()
        await state.set_state(Op.master_password)
        await message.answer("🔐 Master Admin পাসওয়ার্ড লিখুন:")

    def on(*filters):
        return dp.message(*filters)

    def pressed(*labels, commands=()):
        return lambda m: (m.text in labels) or (command_of(m) in commands)

    @on(F.chat.type != "private")
    async def ignore_groups(message):
        return

    @on(lambda m: command_of(m) == "logout" or m.text == "🚪 Logout")
    async def logout(message, state):
        uid = message.from_user.id
        employee_id = sessions.get(uid)
        message_ids = (
            get_employee_chat_message_ids(employee_id, message.chat.id)
            if employee_id else []
        )
        drop(uid)
        for message_id in message_ids:
            try:
                await bot(DeleteMessage(chat_id=message.chat.id, message_id=message_id))
            except TelegramAPIError:
                logging.warning(
                    "Could not clear chat history message %s for employee %s.",
                    message_id,
                    employee_id,
                    exc_info=True,
                )
        await message.answer("🚪 Logout হইছে।")
        await ask_id(message, state)

    @on(lambda m: command_of(m) == "start")
    async def start(message, state):
        if logged_in(message.from_user.id):
            await home(message, state)
        else:
            await ask_id(message, state)

    @on(Op.emp_id, pressed("⬅️ Back", "🏠 Home", commands=("back", "home")))
    @on(Op.password, pressed("⬅️ Back", "🏠 Home", commands=("back", "home")))
    async def restart_login(message, state):
        await ask_id(message, state)

    @on(Op.emp_id)
    async def receive_id(message, state):
        uid = message.from_user.id
        if command_of(message) == "new":
            sessions[uid] = f"NEW-{uid}"
            employee_ids[uid] = sessions[uid]
            roles[uid] = {"new"}
            persist(uid)
            await message.answer("✅ New-user login. শুধু Site Search ব্যবহার করতে পারবেন।")
            await home(message, state, uid)
            return
        value = (message.text or "").strip()
        employee = get_employee(value) if value else None
        if employee is None and value.lower() not in bootstrap:
            await message.answer("❌ এই Employee ID পাওয়া যায়নি। আবার ID লিখুন:")
            return
        await state.update_data(employee_id=employee["employee_id"] if employee else value)
        await state.set_state(Op.password)
        await message.answer("🔒 পাসওয়ার্ড লিখুন:", reply_markup=keyboard())

    def locked(uid):
        failures[uid] = [t for t in failures.get(uid, []) if time.time() - t < 300]
        return len(failures[uid]) >= 5

    def same(a, b):
        return secrets.compare_digest(a.encode(), b.encode())

    @on(Op.password)
    async def receive_password(message, state):
        uid, supplied = message.from_user.id, message.text or ""
        await cleanup.delete_password_message(bot, message)
        if locked(uid):
            await message.answer("⛔ অনেকবার ভুল হইছে। ৫ মিনিট পরে চেষ্টা করুন।")
            return
        if same(supplied, settings.master_admin_password):
            granted = {"admin", "master_admin"}
        elif same(supplied, settings.admin_password):
            granted = {"admin"}
        elif same(supplied, settings.employee_password):
            granted = {"employee"}
        else:
            failures[uid].append(time.time())
            await message.answer("❌ পাসওয়ার্ড মেলেনি। আবার লিখুন:")
            return
        sessions[uid] = (await state.get_data())["employee_id"]
        employee_ids[uid] = sessions[uid]
        roles[uid] = granted
        persist(uid)
        if "admin" in granted:
            register_admin_notification_chat(uid, message.chat.id)
        await home(message, state)

    @on(lambda m: not logged_in(m.from_user.id))
    async def gate(message, state):
        await ask_id(message, state)

    @on(pressed("🏠 Home", "👑 Admin", "👷 Employee", commands=("home", "admin", "employee")))
    async def go_home(message, state):
        await home(message, state)

    @on(pressed("🧾 History", commands=("history", "myhistory")))
    async def show_employee_history(message, state):
        uid = message.from_user.id
        if not logged_in(uid):
            return await ask_id(message, state)
        if is_new_user(uid):
            return await message.answer("⛔ New-user login-এ শুধু Site Search ব্যবহার করা যাবে।")
        employee_id = sessions[uid]
        page_text = (message.text or "").split(maxsplit=1)
        try:
            page = int(page_text[1]) if len(page_text) > 1 else 1
        except ValueError:
            return await message.answer("History page number দিন, যেমন /history 2")
        if page < 1:
            return await message.answer("History page 1 বা তার বেশি হতে হবে।")
        records = get_employee_chat_history(employee_id, limit=20, offset=(page - 1) * 20)
        if not records:
            return await message.answer("এই Employee ID-র history এই page-এ নেই।")
        lines = [
            f"{record['created_at']} · "
            f"{'আপনি' if record['direction'] == 'input' else 'Bot'}: {record['content']}"
            for record in reversed(records)
        ]
        body = f"🧾 আপনার History · {employee_id} · Page {page}\n\n" + "\n".join(lines)
        for start in range(0, len(body), 3900):
            await message.answer(body[start:start + 3900])

    @on(pressed("⬅️ Back", commands=("back",)))
    async def go_back(message, state):
        uid, current = message.from_user.id, await state.get_state()
        stack = stacks.get(uid, ["home"])
        if current is None and len(stack) > 1:
            stack.pop()
        previous = stack[-1]
        await home(message, state)
        if is_master(uid) and previous in ("master", "site_management", "key_management"):
            stacks[uid] = ["home", "master"]
            await message.answer("🔐 Master Admin", reply_markup=master_admin_keyboard())

    async def start_search(message, state, kind):
        await state.clear()
        await state.set_state(Op.key if kind == "key" else Op.site)
        await message.answer(("🗝 চাবি" if kind == "key" else "📍 সাইট") +
                             " কোড লিখুন (একসাথে কয়েকটাও দিতে পারেন)। Back চাপা পর্যন্ত সার্চ চলবে।")

    async def run_search(message, text, kind):
        queries = sitebook.parse_queries(text)
        if len(queries) > 10:
            await message.answer("⚠️ একবারে ১০টা পর্যন্ত দেখানো হবে।")
        for query in queries[:10]:
            found = await asyncio.to_thread(sitebook.search, query)
            if not found:
                await message.answer(f"❌ পাওয়া যায় নাই: {query}")
            for row in found[:10]:
                if kind == "key":
                    await message.answer(key_card(row))
                else:
                    body, markup = site_card(row, is_admin(message.from_user.id))
                    await message.answer(body, reply_markup=markup)

    async def send_find_results(message, text):
        images = await asyncio.to_thread(sitebook.find_table_images, text)
        if not images:
            body = await asyncio.to_thread(sitebook.find_table, text)
            return await message.answer(body)
        for index, image in enumerate(images, start=1):
            caption = f"Site Search · {index}/{len(images)}" if len(images) > 1 else None
            await message.answer_photo(
                BufferedInputFile(image, filename=f"site-search-{index}.png"),
                caption=caption,
            )

    @on(pressed("📍 সাইট", "📍 সাইট সার্চ", commands=("site", "find")))
    async def site_button(message, state):
        is_find = command_of(message) == "find"
        if is_find and is_new_user(message.from_user.id):
            return await message.answer(
                "⛔ New-user login-এ শুধু Site Search ব্যবহার করা যাবে।"
            )
        await start_search(message, state, "site")
        await state.update_data(find_table=is_find)
        if command_of(message) and len(message.text.split(maxsplit=1)) > 1:
            query = message.text.split(maxsplit=1)[1]
            if is_find:
                await send_find_results(message, query)
            else:
                await run_search(message, query, "site")

    @on(Op.site, lambda m: m.text and m.text not in MENU_TEXT and not command_of(m))
    async def site_query(message, state):
        if (await state.get_data()).get("find_table"):
            await send_find_results(message, message.text)
        else:
            await run_search(message, message.text, "site")

    @on(lambda m: not is_admin(m.from_user.id))
    async def employee_only_search(message, state):
        await state.clear()
        if is_new_user(message.from_user.id):
            await message.answer(
                "⛔ New-user login-এ শুধু Site Search ব্যবহার করা যাবে।",
                reply_markup=new_user_menu(),
            )
        else:
            await message.answer(
                "⛔ Employee শুধু সাইট সার্চ করতে পারবেন।",
                reply_markup=employee_menu(),
            )

    @on(pressed("🗝 চাবি", commands=("key",)))
    async def key_button(message, state):
        await start_search(message, state, "key")
        if command_of(message) and len(message.text.split(maxsplit=1)) > 1:
            await run_search(message, message.text.split(maxsplit=1)[1], "key")

    @on(Op.key, lambda m: m.text and m.text not in MENU_TEXT and not command_of(m))
    async def key_query(message, state):
        await run_search(message, message.text, "key")

    # ---------- AI Chat (শুধু Admin) ----------
    async def run_ai(message, question):
        connected = wa_bridge.connected()
        overview = await asyncio.to_thread(monitor_text)
        cards, context = await asyncio.to_thread(
            ai_chat.build, question, overview, connected, lambda row: site_card(row, True), key_card)
        for body, markup in cards[:15]:
            await message.answer(body[:4000], reply_markup=markup)
        answer = await asyncio.to_thread(
            ai_chat.ask_gemini,
            question,
            context,
            get_user_language(message.from_user.id),
        )
        if answer:
            await message.answer(f"🤖 {answer[:3900]}")
        elif not os.getenv("GEMINI_API_KEY", "").strip():
            await message.answer("ℹ️ GEMINI_API_KEY নাই, তাই শুধু রেকর্ডের তথ্য দেখানো হলো।")
        else:
            await message.answer("ℹ️ AI এখন উত্তর দিতে পারছে না; উপরের রেকর্ডের তথ্য দেখুন।")

    @on(pressed("🤖 AI Chat", commands=("ai",)))
    async def ai_button(message, state):
        await state.clear()
        await state.set_state(Op.ai)
        await message.answer("🤖 সাইট, চাবি, TT, মুভমেন্ট বা Employee status নিয়ে প্রশ্ন লিখুন।\n"
                             "যেমন: 0518 er TT ki obostha? / ke ke moving? / 2431 kothay?",
                             reply_markup=keyboard())
        if command_of(message) and len(message.text.split(maxsplit=1)) > 1:
            await run_ai(message, message.text.split(maxsplit=1)[1])

    @on(Op.ai, lambda m: m.text and m.text not in MENU_TEXT and not command_of(m))
    async def ai_query(message, state):
        await run_ai(message, message.text)

    # ---------- WhatsApp ----------
    @on(Op.master_password)
    async def master_password(message, state):
        uid = message.from_user.id
        await cleanup.delete_password_message(bot, message)
        if locked(uid) or not same(message.text or "", settings.master_admin_password):
            failures[uid].append(time.time())
            await state.clear()
            await message.answer("❌ Master পাসওয়ার্ড মেলেনি।", reply_markup=admin_menu())
            return
        roles[uid].add("master_admin")
        persist(uid)
        await state.clear()
        stacks[uid] = ["home", "master"]
        await message.answer("🔐 Master Admin (দরকারি বাটন আবার চাপুন)", reply_markup=master_admin_keyboard())

    @on(pressed("🔐 Master Admin", commands=("masteradmin",)))
    async def master_menu(message, state):
        if not is_master(message.from_user.id):
            return await need_master(message, state)
        await state.clear()
        stacks[message.from_user.id] = ["home", "master"]
        await message.answer("🔐 Master Admin", reply_markup=master_admin_keyboard())

    @on(pressed("🛠 ON-CALL", "🛠 Normal Admin", commands=("oncall",)))
    async def on_call_menu(message, state):
        await state.clear()
        await message.answer("🛠 ON-CALL", reply_markup=normal_admin_keyboard())

    @on(pressed("👷 Employee", commands=("employees",)))
    async def employee_menu_button(message, state):
        await state.clear()
        await message.answer("👷 Employee", reply_markup=employee_admin_keyboard())

    @on(pressed("📱 WhatsApp Connect", commands=("whatsappconnect",)))
    async def wa_connect(message, state):
        if not is_master(message.from_user.id):
            return await need_master(message, state)
        if wa_bridge.connected():
            return await message.answer("✅ WhatsApp কানেক্ট হইছে (আগে থেকেই)")
        register_admin_notification_chat(message.from_user.id, message.chat.id)
        await wa_bridge.request_qr(message.chat.id)
        await message.answer("⏳ QR তৈরি হচ্ছে, কয়েক সেকেন্ডের মধ্যে আসবে...")

    @on(pressed("📶 WhatsApp Status", commands=("whatsappstatus",)))
    async def wa_status(message):
        await message.answer({
            "connected": "✅ WhatsApp কানেক্ট হইছে", "qr": "❌ কানেক্ট হয় নাই — QR স্ক্যানের অপেক্ষা",
            "disconnected": "⚠️ WhatsApp disconnect হইছে", "logged_out": "⚠️ WhatsApp logout হইছে",
        }.get(wa_bridge.status(), "❌ WhatsApp কানেক্ট হয় নাই"))

    @on(pressed("⛔ WhatsApp বন্ধ", commands=("whatsappstop",)))
    async def wa_stop(message, state):
        if not is_master(message.from_user.id):
            return await need_master(message, state)
        await wa_bridge.stop()
        await message.answer("⚠️ WhatsApp বন্ধ করা হইছে।")

    @on(lambda m: (m.text in WA_ONLY or command_of(m) in WA_COMMANDS) and not wa_bridge.connected())
    async def needs_whatsapp(message, state):
        await state.clear()
        await message.answer("❌ WhatsApp কানেক্ট নাই, তাই TT দেখা যাবে না।\nTT: 0 · Moving: 0 · সময়: 00:00")

    # ---------- Monitor / Download / Employee ----------
    @on(pressed("📊 Monitor", commands=("monitor",)))
    async def monitor(message, state):
        uid = message.from_user.id
        await state.clear()
        stop_monitor(uid)
        sent = await message.answer(await asyncio.to_thread(monitor_text), reply_markup=monitor_keyboard())

        async def refresh():
            for _ in range(120):  # ৩০ মিনিট
                await asyncio.sleep(15)
                if not is_admin(uid):
                    return
                try:
                    await bot.edit_message_text(await asyncio.to_thread(monitor_text),
                                                chat_id=message.chat.id, message_id=sent.message_id,
                                                reply_markup=monitor_keyboard())
                except Exception as error:
                    if "not modified" not in str(error):
                        logging.warning("Monitor refresh: %s", error)

        monitors[uid] = asyncio.create_task(refresh())

    async def send_database(chat_id):
        await bot.send_document(chat_id, FSInputFile(sitebook.workbook_path(), filename="site_database.xlsx"),
                                caption=f"📥 সর্বশেষ Site Database · {len(sitebook.rows())} সারি")

    @on(pressed("📥 Site Database ডাউনলোড", commands=("download",)))
    async def download(message, state):
        await state.clear()
        await send_database(message.chat.id)

    async def send_employees(message, offset):
        employees = get_live_employees()
        if not employees:
            return await message.answer("👥 Employee তালিকা খালি। WhatsApp কানেক্ট হলে Daily Activity গ্রুপ থেকে আসবে।")
        for row in employees[offset:offset + 10]:
            e = get_employee(row["employee_id"])
            signal = e["network_type"] or "তথ্য নাই"
            battery = f"{e['battery_percent']}%" if e["battery_percent"] is not None else "তথ্য নাই"
            body = (f"👷 {e['full_name']}\n🪪 ID: {e['employee_id']}\n📱 {e['mobile'] or 'তথ্য নাই'}\n"
                    f"{'🟢 On duty' if fresh(e) else '⚫ Off / update নাই'} · 🔋 {battery} · 📶 {signal}")
            if e["photo"]:
                await message.answer_photo(BufferedInputFile(e["photo"], "photo.jpg"), caption=body)
            else:
                await message.answer(body)
        if offset + 10 < len(employees):
            await message.answer(f"👥 মোট {len(employees)} জন", reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="আরো ➡️", callback_data=f"emps:{offset + 10}")]]))

    @on(pressed("👥 Employee তালিকা", commands=("employees",)))
    async def employee_list(message, state):
        await state.clear()
        await send_employees(message, 0)

    # ---------- সাইট/চাবি যোগ-এডিট, Excel আপলোড ----------
    @on(pressed("➕ সাইট কোড যোগ", commands=("sitecodeadd",)))
    async def add_start(message, state):
        if not is_master(message.from_user.id):
            return await need_master(message, state)
        await state.clear()
        await state.set_state(Op.add)
        await state.update_data(step=0, values={})
        await message.answer("➕ " + ADD_STEPS[0][1])

    @on(Op.add, lambda m: m.text and m.text not in MENU_TEXT and not command_of(m))
    async def add_step(message, state):
        data = await state.get_data()
        step, values = data["step"], data["values"]
        name, text = ADD_STEPS[step][0], message.text.strip()
        try:
            if name == "latlong":
                values["lat"], values["lon"] = sitebook.parse_latlong(text)
            elif name == "code" and not sitebook.CELL_CODE.search(text):
                raise ValueError("সাইট কোড CTG_X0077 বা CTG0077 এর মতো দিন।")
            else:
                values[name] = "" if text == "-" else text
            if step + 1 < len(ADD_STEPS):
                await state.update_data(step=step + 1, values=values)
                return await message.answer("➕ " + ADD_STEPS[step + 1][1])
            await asyncio.to_thread(sitebook.add_site, **values)
        except ValueError as error:
            return await message.answer(f"❌ {error}")
        await state.clear()
        await message.answer(f"✅ সেভ হইছে: {values['code'].upper()} (এখনই সার্চে আসবে)")

    @on(pressed("✏️ সাইট কোড এডিট", "✏️ চাবি এডিট", "➕ চাবি যোগ",
                commands=("sitecodeedit", "keyedit", "keychange", "keyadd")))
    async def edit_start(message, state):
        if not is_master(message.from_user.id):
            return await need_master(message, state)
        await state.clear()
        await state.set_state(Op.edit_code)
        await message.answer("✏️ যে সাইট কোড এডিট করবেন সেটা লিখুন:")

    async def choose_field(message, state, row):
        await state.set_state(Op.edit_field)
        await state.update_data(row=row["row"], code=row["code"])
        await message.answer(key_card(row) + "\n\n✏️ কোনটা বদলাবেন?",
                             reply_markup=keyboard(("সাইট কোড", "জায়গার নাম"), ("ঠিকানা", "Lat-Long"),
                                                   ("থানা",), ("চাবির নম্বর", "বোর্ড লোকেশন")))

    @on(Op.edit_code, lambda m: m.text and m.text not in MENU_TEXT and not command_of(m))
    async def edit_code(message, state):
        found = sitebook.search(message.text.strip())
        if not found:
            return await message.answer("❌ পাওয়া যায় নাই। আবার লিখুন:")
        if len(found) == 1:
            return await choose_field(message, state, found[0])
        await message.answer("⚠️ একাধিক সারি মিলছে, একটা বাছুন:", reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text=f"{r['code']} · সারি {r['row']}",
                                                   callback_data=f"editrow:{r['row']}")] for r in found[:20]]))

    @on(Op.edit_field, lambda m: m.text in FIELDS)
    async def edit_field(message, state):
        await state.update_data(field=FIELDS[message.text])
        await state.set_state(Op.edit_value)
        await message.answer("✏️ নতুন মান লিখুন:")

    @on(Op.edit_value, lambda m: m.text and m.text not in MENU_TEXT and not command_of(m))
    async def edit_value(message, state):
        data = await state.get_data()
        try:
            await asyncio.to_thread(sitebook.edit_site, data["row"], data["code"], data["field"], message.text)
        except ValueError as error:
            return await message.answer(f"❌ {error}")
        await state.clear()
        await message.answer("✅ Excel ও সার্চ দুটোতেই আপডেট হইছে।")

    @on(pressed("🗑 সাইট delete", commands=("sitedelete",)))
    async def delete_start(message, state):
        if not is_master(message.from_user.id):
            return await need_master(message, state)
        await state.clear()
        await state.set_state(Op.delete_code)
        await message.answer("🗑 যে সাইট কোড delete করবেন সেটা লিখুন:")

    @on(Op.delete_code, lambda m: m.text and m.text not in MENU_TEXT and not command_of(m))
    async def delete_code(message, state):
        found = sitebook.search(message.text.strip())
        if not found:
            return await message.answer("❌ পাওয়া যায় নাই। আবার লিখুন:")
        await state.update_data(choices={str(r["row"]): r["code"] for r in found[:20]})
        await message.answer("কোন সারি delete করবেন?", reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text=f"{r['code']} · সারি {r['row']}",
                                                   callback_data=f"delrow:{r['row']}")] for r in found[:20]]))

    @on(pressed("📊 Excel আপলোড", commands=("excelupload",)))
    async def upload_start(message, state):
        if not is_master(message.from_user.id):
            return await need_master(message, state)
        await state.clear()
        await state.set_state(Op.upload)
        await message.answer("📊 নতুন site_database.xlsx পাঠান (আগেরটার backup থাকবে):")

    @on(Op.upload, F.document)
    async def upload(message, state):
        if not is_master(message.from_user.id):
            return await need_master(message, state)
        try:
            with tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / "upload.xlsx"
                await bot.download(message.document.file_id, destination=target)
                count = await asyncio.to_thread(sitebook.replace_workbook, target)
        except Exception as error:
            logging.exception("Excel upload failed")
            return await message.answer(f"❌ Excel নেওয়া যায়নি: {error}")
        await state.clear()
        await message.answer(f"✅ নতুন database চালু: {count} সারি")

    # ---------- inline বাটন ----------
    @dp.callback_query(lambda q: not logged_in(q.from_user.id))
    async def callback_gate(query: CallbackQuery, state):
        await query.answer("আগে /start দিয়ে লগইন করুন।", show_alert=True)

    @dp.callback_query(F.data.in_({"back", "home"}))
    async def callback_home(query: CallbackQuery, state):
        await query.answer()
        await home(query.message, state, query.from_user.id)

    @dp.callback_query(lambda q: not is_admin(q.from_user.id))
    async def callback_forbidden(query: CallbackQuery):
        await query.answer("অনুমতি নাই।", show_alert=True)

    @dp.callback_query(F.data.startswith("emps:"))
    async def more_employees(query: CallbackQuery):
        await query.answer()
        await send_employees(query.message, int(query.data.split(":")[1]))

    @dp.callback_query(F.data.startswith("editrow:"))
    async def pick_row(query: CallbackQuery, state):
        await query.answer()
        number = int(query.data.split(":")[1])
        row = next((r for r in sitebook.rows() if r["row"] == number), None)
        if row and is_master(query.from_user.id):
            await choose_field(query.message, state, row)

    @dp.callback_query(F.data.startswith("delrow:"))
    async def confirm_delete(query: CallbackQuery, state):
        await query.answer()
        number = query.data.split(":")[1]
        code = (await state.get_data()).get("choices", {}).get(number)
        row = next((r for r in sitebook.rows() if str(r["row"]) == number and r["code"] == code), None)
        if not row or not is_master(query.from_user.id):
            return await query.message.answer("❌ আবার 🗑 সাইট delete চাপুন।")
        await state.update_data(target=[row["row"], row["code"]])
        await query.message.answer(
            key_card(row) + f"\n\n⚠️ সারি {row['row']} পুরোটা মুছে যাবে। নিশ্চিত?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🗑 হ্যাঁ, delete", callback_data=f"delyes:{row['row']}"),
                InlineKeyboardButton(text="না", callback_data="delno")]]))

    @dp.callback_query(F.data == "delno")
    async def cancel_delete(query: CallbackQuery, state):
        await query.answer()
        await state.clear()
        await query.message.answer("delete বাতিল।")

    @dp.callback_query(F.data.startswith("delyes:"))
    async def do_delete(query: CallbackQuery, state):
        await query.answer()
        target = (await state.get_data()).get("target")
        if not is_master(query.from_user.id) or not target or str(target[0]) != query.data.split(":")[1]:
            return await query.message.answer("❌ আবার 🗑 সাইট delete চাপুন।")
        await state.clear()  # দুইবার চাপলে দ্বিতীয়বার কিছু মুছবে না
        try:
            await asyncio.to_thread(sitebook.delete_site, *target)
        except ValueError as error:
            return await query.message.answer(f"❌ {error}")
        await query.message.answer(f"✅ delete হইছে: {target[1]}")

    @dp.callback_query(F.data == "mon:excel")
    async def tracking_excel(query: CallbackQuery):
        await query.answer()
        await bot.send_document(query.from_user.id, BufferedInputFile(
            await asyncio.to_thread(events.export_xlsx), "site_tracking.xlsx"), caption="📥 Site Tracking")

    @dp.callback_query(F.data == "mon:moving")
    async def moving(query: CallbackQuery):
        await query.answer()
        chat = query.from_user.id
        items = events.stats()["moving"] if wa_bridge.connected() else []
        if not items:
            return await bot.send_message(chat, "🚚 Moving: 0")
        employees = get_live_employees()
        for item in items:
            live = find_mover(item, employees)
            e = get_employee(live["employee_id"]) if live else None
            found = sitebook.search(item["code"])
            r = sitebook.describe(found[0]) if found else {}
            minutes = int((datetime.now(timezone.utc) - item["moving"]).total_seconds() // 60)
            lines = [f"🚚 {(e['full_name'] if e else item['mover']) or 'নাম নাই'}"
                     + (f" ({e['employee_id']})" if e else ""),
                     f"📍 যাচ্ছে: {item['code']} — {r.get('address') or 'Excel-এ নাই'}",
                     f"🕒 মুভ করছে: {minutes} মিনিট আগে"]
            if e and fresh(e) and e["latitude"] is not None:
                lines.append(f"🗺 এখন: {maps_url(e['latitude'], e['longitude'])}")
                if r.get("lat") is not None and r.get("lon") is not None:
                    km = haversine(e["latitude"], e["longitude"], r["lat"], r["lon"])
                    road = await routing.road_eta(e["latitude"], e["longitude"], r["lat"], r["lon"])
                    if road:
                        lines.append(f"📏 রাস্তায়: {road[0]:.1f} km · ⏱ ETA ≈ {road[1]} মিনিট (ট্রাফিক ছাড়া)")
                    else:
                        lines.append(f"📏 দূরত্ব: {km:.1f} km · ⏱ ETA ≈ {round(km / 20 * 60)} মিনিট (সরলরেখা, ২০ km/h)")
                battery = "তথ্য নাই" if e["battery_percent"] is None else f"{e['battery_percent']}%"
                lines.append(f"🔋 {battery} · 📶 {e['network_type'] or 'তথ্য নাই'}")
            else:
                lines.append("🗺 অ্যাপের লোকেশন নাই, তাই ETA নাই")
            if e and e["photo"]:
                await bot.send_photo(chat, BufferedInputFile(e["photo"], "photo.jpg"), caption="\n".join(lines))
            else:
                await bot.send_message(chat, "\n".join(lines))
