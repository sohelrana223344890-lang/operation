import asyncio
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import tempfile
import unicodedata
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile

from aiogram import Bot, Dispatcher, F
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.methods import DeleteMessage, EditMessageText, SendDocument, SendMessage, SendPhoto
from aiogram.types import (
    BufferedInputFile,
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from openpyxl.utils.exceptions import InvalidFileException
from app import events, sitebook, wa_bridge
from app.employee_seed import seed_employees
from app.operation import register as register_operation
from app.webapi import start_server
from app.site_management_system import split_codes
from app.config import Settings, load_settings, update_password
from app.database import (
    BANGLADESH_TIMEZONE,
    add_employee,
    assign_tt,
    dashboard_status_counts,
    get_active_employees,
    get_active_tts,
    get_employee,
    get_employee_attendance,
    get_live_employees,
    get_office_location,
    get_site,
    get_site_keys,
    get_today_attendance,
    get_today_tasks,
    get_today_tts,
    get_tt_site_history,
    get_tt_tracking_summary,
    get_user_language,
    initialize_database,
    normalize_tracking_site_code,
    remove_employee,
    record_attendance,
    create_manual_tt,
    register_admin_notification_chat,
    record_employee_chat_history,
    save_manual_site_key,
    save_site,
    set_employee_photo,
    set_office_location,
    set_user_language,
    update_employee_profile,
    update_site_key,
)
from app.import_excel import (
    import_keys,
    import_sites,
)
from app.keyboards import (
    admin_keyboard,
    attendance_employee_keyboard,
    attendance_keyboard,
    employee_list_keyboard,
    employee_keyboard,
    employee_management_keyboard,
    excel_type_keyboard,
    home_keyboard,
    master_admin_keyboard,
    normal_admin_keyboard,
    password_target_keyboard,
    tt_list_keyboard,
    tt_keyboard,
    language_keyboard,
    site_detail_keyboard,
    key_management_keyboard,
    site_management_keyboard,
    site_edit_fields_keyboard,
    key_edit_fields_keyboard,
)
from app.whatsapp_qr import load_whatsapp_qr
from app.tt_reporting import generate_tt_export, generate_tt_tracker
from app.localization import (
    LocalizationRequestMiddleware,
    LocalizedButtonInputMiddleware,
    translate_text,
)


class LoginFlow(StatesGroup):
    waiting_for_role_password = State()
    waiting_for_master_password = State()


class SiteLookup(StatesGroup):
    waiting_for_site_code = State()


class MasterFlow(StatesGroup):
    waiting_for_password_target = State()
    waiting_for_new_password = State()
    waiting_for_excel_type = State()
    waiting_for_excel_file = State()
    waiting_for_office_location = State()


class SiteManagementFlow(StatesGroup):
    waiting_for_site_code = State()
    waiting_for_site_name = State()
    waiting_for_site_address = State()
    waiting_for_site_coordinates = State()
    waiting_for_edit_code = State()
    waiting_for_edit_field = State()
    waiting_for_edit_value = State()


class KeyManagementFlow(StatesGroup):
    waiting_for_site_code = State()
    waiting_for_location = State()
    waiting_for_power = State()
    waiting_for_edit_code = State()
    waiting_for_edit_field = State()
    waiting_for_edit_value = State()


class AttendanceFlow(StatesGroup):
    waiting_for_employee = State()
    waiting_for_group_id = State()


class EmployeeFlow(StatesGroup):
    waiting_for_employee_id = State()


class EmployeeManagementFlow(StatesGroup):
    waiting_for_new_employee = State()
    waiting_for_employee_to_remove = State()
    waiting_for_profile_employee_id = State()
    waiting_for_profile_details = State()
    waiting_for_employee_photo = State()


class TTAssignmentFlow(StatesGroup):
    waiting_for_employee_id = State()
    waiting_for_eta = State()


class TTTrackerFlow(StatesGroup):
    waiting_for_site_code = State()
    waiting_for_manual_site_code = State()
    waiting_for_manual_time = State()
    waiting_for_manual_caller = State()
    waiting_for_manual_issue = State()


def has_role(user_id: int, role: str, authenticated_roles: dict[int, set[str]]) -> bool:
    return role in authenticated_roles.get(user_id, set())


def employee_dot(employee: sqlite3.Row) -> str:
    if not employee["is_on_duty"]:
        return "⚫"
    updated_at = employee["updated_at"]
    if not updated_at:
        return "🔴"
    try:
        timestamp = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
    except ValueError:
        return "🔴"
    if (datetime.now(timezone.utc) - timestamp).total_seconds() > 1800:
        return "🔴"
    if employee["gps_on"] == 0 or employee["data_on"] == 0:
        return "🔴"
    return "🟢"


def haversine_km(
    latitude_a: float,
    longitude_a: float,
    latitude_b: float,
    longitude_b: float,
) -> float:
    """দুই coordinates-এর সরলরেখার দূরত্ব কিলোমিটারে হিসাব করুন।"""
    lat_a, lat_b = math.radians(latitude_a), math.radians(latitude_b)
    delta_lat = lat_b - lat_a
    delta_lon = math.radians(longitude_b - longitude_a)
    value = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lon / 2) ** 2
    )
    return 6371.0 * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def extract_site_queries(text: str) -> list[str]:
    """CTG codes বা শুধু সংখ্যা থেকে অনন্য সাইট তালিকা তৈরি করুন."""
    values: list[str] = []
    for token in re.split(r"[,\n;]+", text or ""):
        token = token.strip()
        if not token:
            continue
        for part in re.split(r"\s+", token):
            part = part.strip()
            if not part:
                continue
            match = re.search(r"(?:CTG[_\-\s]*[XYZMSB]?[_\-\s]*)(\d+)|(\d+)", part, re.I)
            if not match:
                continue
            digits = match.group(1) or match.group(2)
            number = str(int(digits))
            code = f"CTG{number}"
            if code not in values:
                values.append(code)
    return values


def decorate_bot_text(text: str) -> str:
    first_character = text.lstrip()[:1]
    if first_character and unicodedata.category(first_character).startswith("S"):
        return text
    return f"ℹ️ {text}"


def format_attendance_time(value: str) -> str:
    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return timestamp.astimezone(BANGLADESH_TIMEZONE).strftime("%Y-%m-%d %H:%M")


class BotMessageMiddleware(BaseRequestMiddleware):
    def __init__(self, employee_ids=None, decorate=True):
        self.employee_ids = employee_ids if employee_ids is not None else {}
        self.decorate = decorate

    @staticmethod
    def _with_navigation(markup):
        back_home = [
            InlineKeyboardButton(text="⬅️ Back", callback_data="back"),
            InlineKeyboardButton(text="🏠 Home", callback_data="home"),
        ]
        if isinstance(markup, InlineKeyboardMarkup):
            rows = [
                [
                    button
                    for button in row
                    if button.callback_data not in {"back", "home"}
                ]
                for row in markup.inline_keyboard
            ]
            rows = [row for row in rows if row]
            rows.append(back_home)
            return InlineKeyboardMarkup(inline_keyboard=rows)

        if isinstance(markup, ReplyKeyboardMarkup):
            rows = [
                [
                    button
                    for button in row
                    if button.text not in {"⬅️ Back", "🏠 Home"}
                ]
                for row in markup.keyboard
            ]
            rows = [row for row in rows if row]
        else:
            rows = []
        rows.append(
            [KeyboardButton(text="⬅️ Back"), KeyboardButton(text="🏠 Home")]
        )
        return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

    async def __call__(self, make_request, bot, method):
        if (
            self.decorate
            and isinstance(method, (SendMessage, SendPhoto))
            and isinstance(method.chat_id, int)
            and method.chat_id > 0
        ):
            method = method.model_copy(
                update={"reply_markup": self._with_navigation(method.reply_markup)}
            )
        if (
            self.decorate
            and isinstance(method, SendMessage)
            and isinstance(method.chat_id, int)
            and method.chat_id > 0
        ):
            method = method.model_copy(
                update={"text": decorate_bot_text(method.text)}
            )
        response = await make_request(bot, method)
        chat_id = getattr(method, "chat_id", None)
        employee_id = self.employee_ids.get(chat_id) if isinstance(chat_id, int) else None
        if employee_id and isinstance(chat_id, int) and chat_id > 0:
            if isinstance(method, SendMessage):
                content, message_id = method.text, getattr(response, "message_id", None)
            elif isinstance(method, SendPhoto):
                content, message_id = method.caption or "[Photo]", getattr(response, "message_id", None)
            elif isinstance(method, SendDocument):
                content, message_id = method.caption or "[File]", getattr(response, "message_id", None)
            elif isinstance(method, EditMessageText):
                content, message_id = method.text, method.message_id
            else:
                content, message_id = "", None
            if content and isinstance(message_id, int):
                try:
                    record_employee_chat_history(
                        employee_id, chat_id, message_id, "output", content
                    )
                except sqlite3.Error:
                    logging.exception("Could not store employee chat output.")
        return response

class PasswordMessageCleanup:
    async def _delete_message(self, bot: Bot, chat_id: int, message_id: int) -> None:
        try:
            await bot(DeleteMessage(chat_id=chat_id, message_id=message_id))
        except TelegramBadRequest:
            return

    async def delete_password_message(self, bot: Bot, message: Message) -> None:
        await self._delete_message(bot, message.chat.id, message.message_id)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = load_settings()
    initialize_database()
    events.ensure_table()
    logging.info("Employees added from seed list: %s.", seed_employees())
    sitebook.sync_database()
    logging.info("Site database loaded: %s rows.", len(sitebook.rows()))
    web_runner = await start_server(settings)
    logging.info("OPERATION Telegram bot database ready; starting polling.")
    bot = Bot(token=settings.bot_token)
    status_bot = Bot(token=settings.bot_token)
    dispatcher = Dispatcher()
    password_cleanup = PasswordMessageCleanup()
    bot.session.middleware(LocalizationRequestMiddleware())
    employee_ids: dict[int, str] = {}
    bot.session.middleware(BotMessageMiddleware(employee_ids))
    status_bot.session.middleware(LocalizationRequestMiddleware())
    status_bot.session.middleware(BotMessageMiddleware(employee_ids, decorate=False))
    dispatcher.message.outer_middleware(LocalizedButtonInputMiddleware())
    authenticated_roles: dict[int, set[str]] = {}
    menu_stacks: dict[int, list[str]] = {}
    tt_status_tasks: dict[int, asyncio.Task] = {}
    tt_status_messages: dict[int, tuple[int, int]] = {}

    register_operation(
        dispatcher, bot, settings, authenticated_roles, menu_stacks, password_cleanup,
        employee_ids,
    )

    menu_details = {
        "home": ("OPERATION — Home", home_keyboard),
        "admin": ("Admin menu", admin_keyboard),
        "employee": ("Employee Menu", employee_keyboard),
        "master": ("Master Admin", master_admin_keyboard),
        "normal_admin": ("ON-CALL", normal_admin_keyboard),
        "site_management": ("সাইট কোড পরিচালনা", site_management_keyboard),
        "key_management": ("চাবি পরিচালনা", key_management_keyboard),
        "attendance": ("Attendance", attendance_keyboard),
        "tt": ("TT Tracker", tt_keyboard),
        "employee_management": ("Employee পরিচালনা", employee_management_keyboard),
        "language": ("ভাষা নির্বাচন করুন / Choose language:", language_keyboard),
    }

    def remember_menu(user_id: int, menu: str) -> None:
        stack = menu_stacks.setdefault(user_id, ["home"])
        if not stack or stack[-1] != menu:
            stack.append(menu)

    def remember_detail_screen(user_id: int, parent_menu: str) -> None:
        menu_stacks.setdefault(user_id, ["home"]).append(parent_menu)

    async def render_tt_status() -> str:
        today = datetime.now(BANGLADESH_TIMEZONE).date().isoformat()
        summary = await asyncio.to_thread(get_tt_tracking_summary, today)
        area_lines = [
            f"• {area}: {count}" for area, count in summary["areas"].items()
        ]
        chattogram_bl = sum(
            1
            for record in summary["records"]
            if record["source_group_role"] == "bl"
            and record["area"] == "Chattogram"
        )
        return (
            f"📡 TT Live Status · {today}\n"
            f"মোট TT: {summary['total']}\n"
            f"Sending receive: {summary['sending']}\n"
            f"TT-র সাথে Sending মিলে: {summary['matched_sending']}\n"
            f"Pending / অসম্পন্ন: {summary['pending']}\n"
            f"সম্পন্ন: {summary['completed']}\n"
            f"BL Chattogram: {chattogram_bl}\n\n"
            "Area অনুযায়ী:\n"
            + ("\n".join(area_lines[:12]) if area_lines else "• কোনো TT নেই")
            + "\n\nপ্রতি ১৫ সেকেন্ডে স্বয়ংক্রিয়ভাবে আপডেট হবে। /ttstop দিয়ে বন্ধ করুন।"
        )

    async def start_tt_status(message: Message) -> None:
        user_id = message.from_user.id
        await stop_tt_status(user_id)
        chat_id = message.chat.id
        sent = await status_bot.send_message(
            chat_id,
            await render_tt_status(),
            reply_markup=home_keyboard(),
        )
        tt_status_messages[user_id] = (chat_id, sent.message_id)

        async def refresh_status() -> None:
            try:
                while True:
                    await asyncio.sleep(15)
                    try:
                        await status_bot.edit_message_text(
                            await render_tt_status(),
                            chat_id=chat_id,
                            message_id=sent.message_id,
                        )
                    except TelegramBadRequest as error:
                        if "message is not modified" in str(error).lower():
                            continue
                        logging.exception("Could not refresh Telegram TT live status.")
                        tt_status_messages.pop(user_id, None)
                        return
                    except TelegramAPIError:
                        logging.exception("Telegram TT live-status update failed.")
            finally:
                if tt_status_tasks.get(user_id) is asyncio.current_task():
                    tt_status_tasks.pop(user_id, None)

        tt_status_tasks[user_id] = asyncio.create_task(refresh_status())

    async def stop_tt_status(user_id: int) -> None:
        task = tt_status_tasks.pop(user_id, None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        status_message = tt_status_messages.pop(user_id, None)
        if status_message:
            try:
                await status_bot.delete_message(*status_message)
            except TelegramBadRequest as error:
                if "message to delete not found" not in str(error).lower():
                    logging.exception("Could not delete Telegram TT live status.")

    def is_valid_tt_site_code(value: str) -> bool:
        compact = re.sub(r"[\s_-]", "", value.upper())
        return bool(re.fullmatch(r"(?:CTG[A-Z]*\d+|CG[A-Z]+\d+)", compact))

    async def begin_tt_site_search(message: Message, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(TTTrackerFlow.waiting_for_site_code)
        await message.answer(
            "সাইট কোড লিখুন, যেমন CTG715:",
            reply_markup=tt_keyboard(),
        )

    async def begin_manual_tt(message: Message, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(TTTrackerFlow.waiting_for_manual_site_code)
        await message.answer(
            "TT-র সাইট কোড লিখুন, যেমন CTG715:",
            reply_markup=tt_keyboard(),
        )

    async def download_tt_tracker(
        message: Message,
        command_args: str | None = None,
    ) -> None:
        if not message.from_user or not has_role(
            message.from_user.id, "admin", authenticated_roles
        ):
            await message.answer("Admin প্রবেশ প্রয়োজন।", reply_markup=home_keyboard())
            return
        if message.chat.type != "private":
            await message.answer("TT Tracker শুধু private chat-এ ডাউনলোড করুন.")
            return
        try:
            report_date = (
                    date.fromisoformat(command_args.strip())
                    if command_args and command_args.strip()
                    else datetime.now(BANGLADESH_TIMEZONE).date()
            )
            report_path = await asyncio.to_thread(generate_tt_tracker, report_date)
        except ValueError:
            await message.answer(
                    "তারিখ YYYY-MM-DD ফরম্যাটে দিন, যেমন /ttdownload 2025-06-30",
                    reply_markup=tt_keyboard(),
            )
            return
        except (OSError, sqlite3.Error, InvalidFileException, BadZipFile):
            logging.exception("TT Tracker download could not be generated.")
            await message.answer(
                    "TT Tracker তৈরি হয়নি। মূল TT Tracker Excel ফাইলটি আছে কি না যাচাই করুন।",
                    reply_markup=tt_keyboard(),
            )
            return
        await message.answer_document(
            FSInputFile(report_path),
            caption=f"📥 TT Tracker · {report_date.isoformat()}",
            reply_markup=tt_keyboard(),
        )

    async def show_tt_site_history(message: Message, site_code: str) -> None:
        requested_code = re.sub(r"[\s_-]", "", site_code.upper())
        if not is_valid_tt_site_code(site_code):
            await message.answer(
                    "সাইট কোড সঠিক নয়। যেমন CTG715 বা CGHTZ03 লিখুন:",
                    reply_markup=tt_keyboard(),
            )
            return
        code = normalize_tracking_site_code(requested_code)
        today = datetime.now(BANGLADESH_TIMEZONE).date().isoformat()
        try:
            tickets, messages = await asyncio.to_thread(
                get_tt_site_history, code, today
            )
        except sqlite3.Error:
            logging.exception("Could not look up TT site history.")
            await message.answer(
                "সাইটের TT history লোড হয়নি। ডাটাবেস সংযোগ যাচাই করুন।",
                reply_markup=tt_keyboard(),
            )
            return
        lines = [f"🔍 {code} · {today}"]
        if tickets:
            lines.append("\nTT / কাজ:")
            for ticket in tickets:
                    lines.append(
                        f"\n• TT#{ticket['tt_id']} · "
                        f"আসছে {format_attendance_time(ticket['received_at'])}"
                        f"\n  প্রেরক: {ticket['sender_name'] or ticket['source_sender_id'] or 'তথ্য নেই'}"
                        f"\n  গ্রুপ/উৎস: {ticket['source_group_name'] or ticket['source_group_role']}"
                        f"\n  receive: "
                        f"{format_attendance_time(ticket['sending_at']) if ticket['sending_at'] else 'অপেক্ষায়'}"
                        f"{' · ' + (ticket['received_by'] or 'প্রেরক অজানা') if ticket['sending_at'] else ''}"
                        f"{' · ' + str(ticket['sending_minutes']) + ' মিনিট' if ticket['sending_minutes'] is not None else ''}"
                        f"\n  কর্মী: {ticket['employee_name'] or ticket['activity_employee_name'] or 'তথ্য নেই'}"
                        f"\n  পৌঁছেছে: {format_attendance_time(ticket['arrival_at']) if ticket['arrival_at'] else 'তথ্য নেই'}"
                        f"\n  কাজ: {ticket['activity'] or ticket['issue'] or 'তথ্য নেই'}"
                        f"\n  অবস্থা: {'✅ শেষ' if ticket['completed_at'] else '⏳ অসম্পন্ন'}"
                        f"{' · ' + format_attendance_time(ticket['completed_at']) if ticket['completed_at'] else ''}"
                        f"{' · ' + str(ticket['completion_minutes']) + ' মিনিটে' if ticket['completion_minutes'] is not None else ''}"
                    )
        if messages:
            lines.append("\nWhatsApp মেসেজ:")
            for item in messages[:15]:
                    lines.append(
                        f"\n• {format_attendance_time(item['received_at'])} · "
                        f"{item['source_group_name'] or item['source_group_role']}"
                        f"\n  {item['sender_name'] or item['source_sender_id']}: "
                        f"{item['message_text'][:500]}"
                    )
        if not tickets and not messages:
            lines.append("\nআজ এই সাইটের কোনো TT বা রিপোর্ট পাওয়া যায়নি।")
        remember_detail_screen(message.from_user.id, "tt")
        await message.answer("\n".join(lines), reply_markup=tt_keyboard())

    async def send_menu(message: Message, menu: str) -> None:
        title, keyboard_factory = menu_details[menu]
        remember_menu(message.from_user.id, menu)
        await message.answer(title, reply_markup=keyboard_factory())

    async def request_employee_id(message: Message, state: FSMContext) -> None:
        await state.set_state(EmployeeFlow.waiting_for_employee_id)
        await message.answer("আপনার Employee ID লিখুন:")

    async def go_home_screen(message: Message, state: FSMContext) -> None:
        await state.clear()
        menu_stacks[message.from_user.id] = ["home"]
        await message.answer("OPERATION — Home", reply_markup=home_keyboard())

    async def go_back_screen(message: Message, state: FSMContext) -> None:
        current_state = await state.get_state()
        stack = menu_stacks.setdefault(message.from_user.id, ["home"])
        if current_state is None and len(stack) > 1:
            stack.pop()
        await state.clear()
        menu = stack[-1] if stack else "home"
        await send_menu(message, menu)

    async def open_admin_destination(
        message: Message,
        state: FSMContext,
        target: str,
        command_args: str | None = None,
    ) -> None:
        await state.clear()
        if target == "site":
            await state.set_state(SiteLookup.waiting_for_site_code)
            await state.update_data(lookup_type="site")
            await message.answer("সাইট কোড লিখুন, যেমন CTG0715:")
        elif target == "key":
            await state.set_state(SiteLookup.waiting_for_site_code)
            await state.update_data(lookup_type="keys")
            await message.answer("যে সাইটের চাবি দেখতে চান, সেই সাইট কোড লিখুন:")
        elif target == "tt":
            await send_menu(message, "tt")
        elif target == "ttsite":
            await begin_tt_site_search(message, state)
        elif target == "ttmanual":
            await begin_manual_tt(message, state)
        elif target == "ttdownload":
            await download_tt_tracker(message, command_args)
        elif target == "attendance":
            await send_menu(message, "attendance")
        elif target == "ttstatus":
            if message.chat.type != "private":
                await message.answer("TT live status শুধু private chat-এ দেখানো যাবে।")
                return
            await start_tt_status(message)
        elif target == "ttstop":
            await stop_tt_status(message.from_user.id)
            await message.answer("TT live status বন্ধ করা হয়েছে।")
        elif target == "ttexport":
            date_input = message.text if command_args is None else command_args
            raw_date = (date_input or "").split(maxsplit=1)
            try:
                report_date = (
                    date.fromisoformat(raw_date[1].strip())
                    if len(raw_date) > 1
                    else datetime.now(BANGLADESH_TIMEZONE).date()
                )
            except ValueError:
                await message.answer(
                    "তারিখ YYYY-MM-DD ফরম্যাটে দিন। উদাহরণ: /ttexport 2025-06-30"
                )
                return
            try:
                report_path = await asyncio.to_thread(generate_tt_export, report_date)
            except (OSError, sqlite3.Error, InvalidFileException, BadZipFile):
                logging.exception("TT Excel export could not be generated.")
                await message.answer(
                    "TT Excel রিপোর্ট তৈরি হয়নি। Template ও ডাটাবেসের ফাইল access যাচাই করুন।"
                )
                return
            await message.answer_document(
                FSInputFile(report_path),
                caption=(
                    f"📊 {report_date.isoformat()} · 07:00–17:00 TT রিপোর্ট"
                ),
                reply_markup=home_keyboard(),
            )

    async def open_master_action(
        message: Message,
        state: FSMContext,
        action: str,
    ) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer(
                "Master Admin প্রবেশ প্রয়োজন.",
                reply_markup=master_admin_keyboard(),
            )
            return
        await state.clear()
        if action == "sitecodeadd":
            await state.set_state(SiteManagementFlow.waiting_for_site_code)
            await message.answer("সাইট কোড লিখুন, যেমন CTG715:")
        elif action == "sitecodeedit":
            await state.set_state(SiteManagementFlow.waiting_for_edit_code)
            await message.answer("যে সাইট কোড এডিট করবেন সেটি লিখুন:")
        elif action == "keyadd":
            await state.set_state(KeyManagementFlow.waiting_for_site_code)
            await message.answer("চাবির সাইট কোড লিখুন:")
        elif action == "keyedit":
            await state.set_state(KeyManagementFlow.waiting_for_edit_code)
            await message.answer("যে সাইটের চাবি এডিট করবেন তার সাইট কোড লিখুন:")
        elif action == "passwordchange":
            await state.set_state(MasterFlow.waiting_for_password_target)
            await message.answer(
                "কোন পাসওয়ার্ড পরিবর্তন করবেন?",
                reply_markup=password_target_keyboard(),
            )
        elif action == "excelupload":
            await state.set_state(MasterFlow.waiting_for_excel_type)
            await message.answer(
                "কোন ধরনের Excel আপলোড করবেন?",
                reply_markup=excel_type_keyboard(),
            )
        elif action == "whatsappconnect":
            await show_whatsapp_qr(message)

    async def route_command(message: Message, state: FSMContext) -> None:
        command = (message.text or "").split(maxsplit=1)[0].split("@")[0].lstrip("/").lower()
        if command == "start":
            await state.clear()
            menu_stacks[message.from_user.id] = ["home"]
            on_duty, open_tts, problem_employees = dashboard_status_counts()
            await message.answer(
                "🟢 OPERATION · SYSTEM STATUS\n"
                f"🟢 অন ডিউটি: {on_duty}\n"
                f"📋 চালু TT: {open_tts}\n"
                f"🔴 সমস্যা আছে: {problem_employees}\n\n"
                "প্রবেশের ধরন নির্বাচন করুন:",
                reply_markup=home_keyboard(),
            )
        elif command == "home":
            await go_home_screen(message, state)
        elif command == "back":
            await go_back_screen(message, state)
        elif command == "language":
            await state.clear()
            await send_menu(message, "language")
        elif command in {
            "admin", "employee", "site", "key", "tt", "ttsite",
            "ttmanual", "ttdownload",
        }:
            await state.clear()
            if has_role(message.from_user.id, "admin", authenticated_roles) and command != "employee":
                await open_admin_destination(
                    message, state, command,
                    command_args=" ".join((message.text or "").split()[1:]) or None,
                )
                return
            role = "employee" if command == "employee" else "admin"
            await state.set_state(LoginFlow.waiting_for_role_password)
            await state.update_data(
                role=role,
                pending_command=(
                    command
                    if command in {
                        "site", "key", "tt", "ttsite", "ttmanual", "ttdownload"
                    }
                    else None
                ),
                pending_command_args=(
                    " ".join((message.text or "").split()[1:])
                    if command == "ttdownload"
                    else None
                ),
            )
            await message.answer(
                "Employee পাসওয়ার্ড লিখুন:"
                if role == "employee"
                else "Admin পাসওয়ার্ড লিখুন:"
            )
        elif command in {"ttstatus", "ttstop", "ttexport"}:
            if message.chat.type != "private":
                await message.answer("এই TT tracking command শুধু private chat-এ ব্যবহার করুন.")
                return
            if has_role(message.from_user.id, "admin", authenticated_roles):
                await open_admin_destination(
                    message,
                    state,
                    command,
                    command_args=(
                        " ".join((message.text or "").split()[1:])
                        if command == "ttexport"
                        else None
                    ),
                )
                return
            await state.clear()
            await state.set_state(LoginFlow.waiting_for_role_password)
            await state.update_data(
                role="admin",
                pending_command=command,
                pending_command_args=(
                    " ".join((message.text or "").split()[1:])
                    if command == "ttexport"
                    else None
                ),
            )
            await message.answer("Admin পাসওয়ার্ড লিখুন:")
        elif command == "masteradmin" or command in {
            "sitecodeadd",
            "sitecodeedit",
            "keyadd",
            "keyedit",
            "keychange",
            "passwordchange",
            "excelupload",
            "whatsappconnect",
        }:
            await state.clear()
            action = {
                "sitecodeadd": "sitecodeadd",
                "sitecodeedit": "sitecodeedit",
                "keyadd": "keyadd",
                "keyedit": "keyedit",
                "keychange": "keyedit",
                "passwordchange": "passwordchange",
                "excelupload": "excelupload",
                "whatsappconnect": "whatsappconnect",
            }.get(command, "menu")
            if has_role(message.from_user.id, "master_admin", authenticated_roles):
                await open_master_action(message, state, action)
                return
            await state.set_state(LoginFlow.waiting_for_master_password)
            await state.update_data(master_direct=True, master_command=action)
            await message.answer("Master Admin পাসওয়ার্ড লিখুন:")
        elif command == "attendance":
            await state.clear()
            await send_menu(message, "attendance")

    @dispatcher.message(CommandStart())
    async def start(message: Message, state: FSMContext) -> None:
        logging.info("Received /start command.")
        await state.clear()
        menu_stacks[message.from_user.id] = ["home"]
        language = get_user_language(message.from_user.id)
        if language == "en":
            await message.answer(
                "🟢 OPERATION · SYSTEM STATUS\n"
                "Select login type:",
                reply_markup=home_keyboard(),
            )
            return
        on_duty, open_tts, problem_employees = dashboard_status_counts()
        await message.answer(
            "🟢 OPERATION · SYSTEM STATUS\n"
            f"🟢 অন ডিউটি: {on_duty}\n"
            f"📋 চালু TT: {open_tts}\n"
            f"🔴 সমস্যা আছে: {problem_employees}\n\n"
            "প্রবেশের ধরন নির্বাচন করুন:",
            reply_markup=home_keyboard(),
        )

    @dispatcher.message(
        Command(
            commands=[
                "start", "back", "home", "admin", "masteradmin", "employee",
                "language", "site", "key", "tt", "attendance", "sitecodeadd",
                "sitecodeedit", "keyadd", "keyedit", "keychange",
                "passwordchange", "excelupload", "whatsappconnect",
                "ttstatus", "ttstop", "ttexport", "ttsite", "ttmanual",
                "ttdownload",
            ]
        )
    )
    async def slash_command(message: Message, state: FSMContext) -> None:
        await route_command(message, state)

    @dispatcher.message(Command("find"))
    async def find_full_details(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await message.answer("আগে /admin দিয়ে প্রবেশ করুন।")
            return
        await state.clear()
        parts = (message.text or "").split(maxsplit=1)
        codes = split_codes(parts[1]) if len(parts) == 2 else []
        if not codes:
            await message.answer("এক বা একাধিক site code দিন, যেমন: /find CTG0518 0748")
            return
        await message.answer(await asyncio.to_thread(sitebook.find_table, " ".join(codes)))

    @dispatcher.message(F.text == "🌐 Language")
    async def choose_language(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer(
            "ভাষা নির্বাচন করুন / Choose language:",
            reply_markup=language_keyboard(),
        )

    @dispatcher.message(F.text.in_({"বাংলা", "English"}))
    async def save_language(message: Message, state: FSMContext) -> None:
        language = "en" if message.text == "English" else "bn"
        set_user_language(message.from_user.id, language)
        await state.clear()
        menu_stacks[message.from_user.id] = ["home"]
        if language == "en":
            await message.answer(
                "Language set to English.",
                reply_markup=home_keyboard(),
            )
        else:
            await message.answer(
                "ভাষা বাংলায় পরিবর্তন হয়েছে।",
                reply_markup=home_keyboard(),
            )

    @dispatcher.message(F.text == "🏠 Home")
    async def go_home(message: Message, state: FSMContext) -> None:
        await go_home_screen(message, state)

    @dispatcher.message(F.text == "⬅️ Back")
    async def go_back(message: Message, state: FSMContext) -> None:
        await go_back_screen(message, state)

    @dispatcher.message(F.text.in_({"👑 Admin", "👷 Employee"}))
    async def request_role_password(message: Message, state: FSMContext) -> None:
        role = "admin" if message.text == "👑 Admin" else "employee"
        await state.update_data(role=role)
        await state.set_state(LoginFlow.waiting_for_role_password)
        await message.answer("পাসওয়ার্ড লিখুন:")

    @dispatcher.message(LoginFlow.waiting_for_role_password)
    async def verify_role_password(message: Message, state: FSMContext) -> None:
        await password_cleanup.delete_password_message(bot, message)
        data = await state.get_data()
        role = data.get("role")
        pending_command = data.get("pending_command")
        pending_command_args = data.get("pending_command_args")
        expected = (
            settings.admin_password
            if role == "admin"
            else settings.employee_password
            if role == "employee"
            else ""
        )
        supplied = message.text or ""

        if not secrets.compare_digest(supplied, expected):
            await message.answer(
                "পাসওয়ার্ডটি মেলেনি। অনুগ্রহ করে আরেকবার চেষ্টা করুন:",
                reply_markup=home_keyboard(),
            )
            return

        await state.clear()
        if role == "admin":
            authenticated_roles.setdefault(message.from_user.id, set()).add("admin")
            if message.chat.type == "private":
                register_admin_notification_chat(
                    message.from_user.id,
                    message.chat.id,
                )
            if pending_command:
                await open_admin_destination(
                    message,
                    state,
                    pending_command,
                    command_args=pending_command_args,
                )
                return
            await send_menu(message, "admin")
        else:
            authenticated_roles.setdefault(message.from_user.id, set()).add("employee")
            await request_employee_id(message, state)

    @dispatcher.message(EmployeeFlow.waiting_for_employee_id)
    async def show_employee_profile_by_id(
        message: Message,
        state: FSMContext,
    ) -> None:
        if not has_role(message.from_user.id, "employee", authenticated_roles):
            await state.clear()
            await message.answer(
                "Employee password দিয়ে প্রবেশ করুন।",
                reply_markup=home_keyboard(),
            )
            return
        employee_id = (message.text or "").strip()
        employee = get_employee(employee_id)
        if employee is None:
            await message.answer("এই Employee ID পাওয়া যায়নি। আবার ID লিখুন:")
            return

        today = datetime.now(BANGLADESH_TIMEZONE).date().isoformat()
        attendance = get_employee_attendance(employee["employee_id"])
        today_attendance = next(
            (row for row in attendance if row["attendance_date"] == today),
            None,
        )
        details = [
            f"👷 নাম: {employee['full_name']}",
            f"🪪 Employee ID: {employee['employee_id']}",
            f"📱 ফোন: {employee['mobile'] or 'তথ্য নেই'}",
            (
                f"📋 আজকের Attendance: ✅ আছে · "
                f"{format_attendance_time(today_attendance['marked_at'])}"
                if today_attendance
                else "📋 আজকের Attendance: ❌ নেই"
            ),
        ]
        if attendance:
            details.append("\nসাম্প্রতিক Attendance:")
            details.extend(
                f"• {row['attendance_date']} · "
                f"{format_attendance_time(row['marked_at'])}"
                for row in attendance
            )
        else:
            details.append("\nএখনও কোনো Attendance রেকর্ড নেই।")

        if employee["photo"]:
            await message.answer_photo(
                BufferedInputFile(
                    employee["photo"],
                    filename=f"{employee['employee_id']}-photo.jpg",
                ),
                caption=f"{employee['full_name']} · {employee['employee_id']}",
            )
        await state.clear()
        await message.answer(
            "\n".join(details),
            reply_markup=employee_keyboard(),
        )

    @dispatcher.message(F.text == "🔐 Master Admin")
    async def request_master_password(message: Message, state: FSMContext) -> None:
        if "admin" not in authenticated_roles.get(message.from_user.id, set()):
            await message.answer("আগে Admin হিসেবে প্রবেশ করুন।", reply_markup=home_keyboard())
            return
        await state.set_state(LoginFlow.waiting_for_master_password)
        await state.update_data(master_direct=False)
        await message.answer("Master Admin পাসওয়ার্ড লিখুন:")

    @dispatcher.message(LoginFlow.waiting_for_master_password)
    async def verify_master_password(message: Message, state: FSMContext) -> None:
        await password_cleanup.delete_password_message(bot, message)
        data = await state.get_data()
        master_direct = data.get("master_direct", False)
        if not master_direct and "admin" not in authenticated_roles.get(message.from_user.id, set()):
            await state.clear()
            await message.answer("আগে Admin হিসেবে প্রবেশ করুন।", reply_markup=home_keyboard())
            return
        supplied = message.text or ""
        if not secrets.compare_digest(supplied, settings.master_admin_password):
            await message.answer(
                "Master Admin পাসওয়ার্ডটি মেলেনি। আবার চেষ্টা করুন:",
                reply_markup=admin_keyboard(),
            )
            return

        await state.clear()
        authenticated_roles.setdefault(message.from_user.id, set()).add("master_admin")
        master_command = data.get("master_command", "menu")
        if master_command == "menu":
            await send_menu(message, "master")
        else:
            await open_master_action(message, state, master_command)

    @dispatcher.message(F.text == "📱 WhatsApp Connect")
    async def show_whatsapp_qr(message: Message) -> None:
        if message.chat.type != "private":
            await message.answer("WhatsApp QR শুধু private chat-এ দেখানো যাবে।")
            return
        if not message.from_user or not has_role(
            message.from_user.id,
            "master_admin",
            authenticated_roles,
        ):
            await message.answer("WhatsApp QR দেখতে Master Admin প্রবেশ প্রয়োজন।")
            return

        try:
            qr_status, qr_path = load_whatsapp_qr()
            for _ in range(8):
                if qr_status not in {"not_ready", "starting", "expired"}:
                    break
                await asyncio.sleep(0.5)
                qr_status, qr_path = load_whatsapp_qr()
        except (OSError, RuntimeError, ValueError):
            logging.exception("Could not read the WhatsApp pairing QR.")
            await message.answer(
                "WhatsApp QR status পড়া যায়নি। Bridge log দেখে আবার চেষ্টা করুন।"
            )
            return

        if qr_status == "connected":
            await message.answer("WhatsApp ইতিমধ্যে connected আছে।")
        elif qr_status == "logged_out":
            await message.answer(
                "WhatsApp session logged out। Render worker restart করুন, "
                "তারপর WhatsApp Connect আবার চাপুন।"
            )
        elif qr_status == "expired":
            await message.answer(
                "এই QR code-এর মেয়াদ শেষ। কিছুক্ষণ অপেক্ষা করে WhatsApp Connect আবার চাপুন।"
            )
        elif qr_status == "qr" and qr_path:
            await message.answer_photo(
                FSInputFile(qr_path),
                caption=(
                    "WhatsApp → Linked devices → Link a device থেকে scan করুন। "
                    "QR code দ্রুত expire হয়; না হলে WhatsApp Connect আবার চাপুন।"
                ),
            )
        elif qr_status == "starting":
            await message.answer(
                "WhatsApp bridge এখনো চালু হচ্ছে। কয়েক সেকেন্ড অপেক্ষা করে "
                "WhatsApp Connect আবার চাপুন।"
            )
        elif qr_status == "disconnected":
            await message.answer(
                "WhatsApp bridge disconnected। Render logs-এ whatsapp-bridge "
                "process ও connection error দেখুন।"
            )
        else:
            await message.answer(
                "WhatsApp bridge-এর status পাওয়া যায়নি। Latest Docker image deploy "
                "হয়েছে এবং Supervisor-এ whatsapp-bridge RUNNING আছে কিনা যাচাই করুন।"
            )

    @dispatcher.message(F.text.in_({"🛠 ON-CALL", "🛠 Normal Admin"}))
    async def show_normal_admin(message: Message) -> None:
        if "admin" not in authenticated_roles.get(message.from_user.id, set()):
            await message.answer("আগে Admin হিসেবে প্রবেশ করুন।", reply_markup=home_keyboard())
            return
        await send_menu(message, "normal_admin")

    @dispatcher.message(F.text == "📍 সাইট কোড পরিচালনা")
    async def show_site_management(message: Message) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer(
                "Master Admin প্রবেশ প্রয়োজন।",
                reply_markup=master_admin_keyboard(),
            )
            return
        await send_menu(message, "site_management")

    @dispatcher.message(F.text == "🗝 চাবি পরিচালনা")
    async def show_key_management(message: Message) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer(
                "Master Admin প্রবেশ প্রয়োজন।",
                reply_markup=master_admin_keyboard(),
            )
            return
        await send_menu(message, "key_management")

    @dispatcher.message(F.text == "📋 Attendance")
    async def show_attendance_menu(message: Message) -> None:
        await send_menu(message, "attendance")

    @dispatcher.message(F.text == "✋ ম্যানুয়াল Attendance")
    async def request_manual_attendance(message: Message, state: FSMContext) -> None:
        employees = get_active_employees()
        if not employees:
            await message.answer("সক্রিয় Employee তালিকা খালি।")
            return
        await state.set_state(AttendanceFlow.waiting_for_employee)
        await message.answer(
            "কর্মীর নাম বা Employee ID বাছাই/লিখুন:",
            reply_markup=attendance_employee_keyboard(
                [(row["employee_id"], row["full_name"]) for row in employees]
            ),
        )

    @dispatcher.message(AttendanceFlow.waiting_for_employee)
    async def save_manual_attendance(message: Message, state: FSMContext) -> None:
        value = (message.text or "").strip()
        employees = get_active_employees()
        employee = next(
            (
                row for row in employees
                if row["employee_id"].casefold() == value.casefold()
                or row["full_name"].casefold() == value.casefold()
            ),
            None,
        )
        if employee is None:
            await message.answer("নাম/ID তালিকায় নেই। আবার বাছাই বা লিখুন:")
            return
        created = record_attendance(employee["employee_id"])
        await state.clear()
        await message.answer(
            f"✅ Attendance হইছে: {employee['full_name']}"
            if created
            else f"আজকের Attendance আগেই আছে: {employee['full_name']}",
            reply_markup=attendance_keyboard(),
        )

    @dispatcher.message(F.text == "👥 Attendance গ্রুপ কানেক্ট")
    async def request_attendance_group(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer(
                "Attendance WhatsApp গ্রুপ সেট করতে Master Admin প্রবেশ প্রয়োজন।",
                reply_markup=attendance_keyboard(),
            )
            return
        await state.set_state(AttendanceFlow.waiting_for_group_id)
        await message.answer(
            "WhatsApp গ্রুপের ID লিখুন (যেমন 120363...@g.us)। "
            "ID bridge চালুর পর terminal-এ দেখা যায়:"
        )

    @dispatcher.message(AttendanceFlow.waiting_for_group_id)
    async def save_attendance_group(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        group_id = (message.text or "").strip()
        if not re.fullmatch(r"[\w.-]+@g\.us", group_id):
            await message.answer("সঠিক WhatsApp group ID লিখুন, যেমন 120363...@g.us:")
            return
        database_path = Path(
            os.getenv("DATABASE_PATH", "").strip() or "data/operation.db"
        )
        if not database_path.is_absolute():
            database_path = Path(__file__).resolve().parents[1] / database_path
        config_path = database_path.parent / "whatsapp-attendance-group.json"
        temporary_path = None
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=config_path.parent,
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                temporary_file.write(json.dumps({"group_id": group_id}))
            temporary_path.chmod(0o600)
            temporary_path.replace(config_path)
        except OSError as error:
            logging.exception("Attendance group configuration could not be saved.")
            await message.answer(f"গ্রুপ সংরক্ষণ করা যায়নি: {error}")
            return
        finally:
            if temporary_path and temporary_path.exists():
                temporary_path.unlink()
        await state.clear()
        await message.answer(
            f"✅ Attendance WhatsApp গ্রুপ সংরক্ষিত: {group_id}",
            reply_markup=attendance_keyboard(),
        )

    @dispatcher.message(F.text == "📊 আজকের Attendance")
    async def show_today_attendance(message: Message) -> None:
        present, absent = get_today_attendance()
        present_lines = [
            f"✅ {row['full_name']} ({row['employee_id']}) · "
            f"{format_attendance_time(row['marked_at'])}"
            for row in present
        ]
        absent_lines = [
            f"❌ {row['full_name']} ({row['employee_id']})"
            for row in absent
        ]
        await message.answer(
            "📊 আজকের Attendance\n\n"
            f"উপস্থিত ({len(present)}):\n"
            + ("\n".join(present_lines) if present_lines else "কেউ Attendance দেয়নি")
            + f"\n\nঅনুপস্থিত ({len(absent)}):\n"
            + ("\n".join(absent_lines) if absent_lines else "সবাই উপস্থিত"),
            reply_markup=attendance_keyboard(),
        )

    @dispatcher.message(F.text == "📍 সাইট")
    async def request_site_code(message: Message, state: FSMContext) -> None:
        if "admin" not in authenticated_roles.get(message.from_user.id, set()):
            await message.answer("আগে Admin হিসেবে প্রবেশ করুন।", reply_markup=home_keyboard())
            return
        await state.set_state(SiteLookup.waiting_for_site_code)
        await state.update_data(lookup_type="site")
        await message.answer("সাইট কোড লিখুন, যেমন CTG0715:")

    @dispatcher.message(SiteLookup.waiting_for_site_code)
    async def show_site_details(message: Message, state: FSMContext) -> None:
        if "admin" not in authenticated_roles.get(message.from_user.id, set()):
            await state.clear()
            await message.answer("আগে Admin হিসেবে প্রবেশ করুন।", reply_markup=home_keyboard())
            return

        flow_data = await state.get_data()
        queries = extract_site_queries(message.text or "")
        if not queries:
            await message.answer(
                "সাইট কোডটি ঠিক মনে হচ্ছে না। যেমন: CTG715 অথবা 715",
                reply_markup=normal_admin_keyboard(),
            )
            return

        if flow_data.get("lookup_type") == "keys":
            await state.clear()
            found_any = False
            not_found: list[str] = []
            for code in queries:
                keys = get_site_keys(code)
                if not keys:
                    not_found.append(code)
                    continue
                found_any = True
                site = get_site(code)
                place = site["site_name"] if site and site["site_name"] else ""
                for item in keys:
                    details = str(item["key_details"] or "").strip()
                    power_match = re.search(r"APLOY[^,\n]*", details, re.I)
                    power = power_match.group(0).strip() if power_match else ""
                    if not power and item["source_sheet"] == "manual":
                        power = details
                    location = str(item["board_location"] or "").strip()
                    lines = [f"🔑 {code}-এর চাবি"]
                    if location:
                        lines.append(f"📍 অবস্থান: {location}")
                    if power:
                        lines.append(f"⚡ পাওয়ার: {power}")
                    if place:
                        lines.append(f"🏠 জায়গা: {place}")
                    await message.answer(
                        "\n".join(lines),
                        reply_markup=normal_admin_keyboard(),
                    )
            if not_found:
                await message.answer(
                    "\n".join(f"❌ পাওয়া যায় নাই: {code}" for code in not_found),
                    reply_markup=normal_admin_keyboard(),
                )
            return

        await state.clear()
        not_found: list[str] = []
        for code in queries:
            site = get_site(code)
            if site is None:
                not_found.append(code)
                continue
            office_location = get_office_location()
            keys = get_site_keys(code)
            key_locations = [
                str(item["board_location"]).strip()
                for item in keys
                if item["board_location"]
            ]
            key_text = ", ".join(dict.fromkeys(key_locations)) if key_locations else "তথ্য নেই"
            lines = [
                f"📍 {code}",
                f"🏠 জায়গা: {site['site_name'] or 'তথ্য নেই'}",
                f"🗺 ঠিকানা: {site['address'] or 'তথ্য নেই'}",
                f"📌 Lat-Long: {site['latitude']:.5f}, {site['longitude']:.5f}",
                f"🔑 চাবি: {key_text}",
            ]
            if office_location:
                lines.append(
                    f"📏 অফিস থেকে দূরত্ব: "
                    f"{haversine_km(*office_location, site['latitude'], site['longitude']):.1f} km"
                )
            await message.answer(
                "\n".join(lines),
                reply_markup=site_detail_keyboard(code, site["latitude"], site["longitude"]),
            )
        if not_found:
            await message.answer(
                "\n".join(f"❌ পাওয়া যায় নাই: {code}" for code in not_found),
                reply_markup=normal_admin_keyboard(),
            )

    @dispatcher.message(F.text.in_({"➕ সাইট কোড যোগ", "/sitecodeadd"}))
    async def request_site_code_add(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        await state.set_state(SiteManagementFlow.waiting_for_site_code)
        await message.answer("সাইট কোড লিখুন, যেমন CTG715:")

    @dispatcher.message(SiteManagementFlow.waiting_for_site_code)
    async def receive_new_site_code(message: Message, state: FSMContext) -> None:
        code = extract_site_queries(message.text or "")
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        if len(code) != 1:
            await message.answer("একটি সঠিক সাইট কোড লিখুন, যেমন CTG715:")
            return
        await state.update_data(site_code=code[0])
        await state.set_state(SiteManagementFlow.waiting_for_site_name)
        await message.answer("জায়গার নাম লিখুন:")

    @dispatcher.message(SiteManagementFlow.waiting_for_site_name)
    async def receive_new_site_name(message: Message, state: FSMContext) -> None:
        site_name = (message.text or "").strip()
        if not site_name or len(site_name) > 200:
            await message.answer("জায়গার নাম ১ থেকে ২০০ অক্ষরের মধ্যে লিখুন:")
            return
        await state.update_data(site_name=site_name)
        await state.set_state(SiteManagementFlow.waiting_for_site_address)
        await message.answer("সাইটের ঠিকানা লিখুন:")

    @dispatcher.message(SiteManagementFlow.waiting_for_site_address)
    async def receive_new_site_address(message: Message, state: FSMContext) -> None:
        address = (message.text or "").strip()
        if not address or len(address) > 500:
            await message.answer("ঠিকানা ১ থেকে ৫০০ অক্ষরের মধ্যে লিখুন:")
            return
        await state.update_data(address=address)
        await state.set_state(SiteManagementFlow.waiting_for_site_coordinates)
        await message.answer("Lat-Long লিখুন, যেমন 22.3569, 91.7832:")

    @dispatcher.message(SiteManagementFlow.waiting_for_site_coordinates)
    async def save_new_site(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        values = re.split(r"\s*[,;]\s*", (message.text or "").strip())
        try:
            if len(values) != 2:
                raise ValueError
            latitude, longitude = map(float, values)
            if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                raise ValueError
        except ValueError:
            await message.answer("সঠিক Lat-Long লিখুন, যেমন 22.3569, 91.7832:")
            return
        data = await state.get_data()
        save_site(
            data["site_code"],
            data["site_name"],
            data["address"],
            latitude,
            longitude,
        )
        await state.clear()
        await message.answer(
            "✅ সেভ হইছে\n"
            f"📍 সাইট কোড: {data['site_code']}\n"
            f"🏠 জায়গার নাম: {data['site_name']}\n"
            f"🗺 ঠিকানা: {data['address']}\n"
            f"📌 Lat-Long: {latitude}, {longitude}",
            reply_markup=site_management_keyboard(),
        )

    @dispatcher.message(F.text.in_({"✏️ সাইট কোড এডিট", "/sitecodeedit"}))
    async def request_site_edit(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        await state.set_state(SiteManagementFlow.waiting_for_edit_code)
        await message.answer("যে সাইট কোড এডিট করবেন সেটি লিখুন:")

    @dispatcher.message(SiteManagementFlow.waiting_for_edit_code)
    async def receive_site_edit_code(message: Message, state: FSMContext) -> None:
        codes = extract_site_queries(message.text or "")
        if len(codes) != 1:
            await message.answer("একটি সঠিক সাইট কোড লিখুন:")
            return
        site = get_site(codes[0])
        if site is None:
            await message.answer("এই সাইট কোড ডাটাবেসে নেই। আবার লিখুন:")
            return
        await state.update_data(site_code=site["site_code"])
        await state.set_state(SiteManagementFlow.waiting_for_edit_field)
        await message.answer(
            f"বর্তমান তথ্য:\n📍 {site['site_code']}\n"
            f"🏠 জায়গার নাম: {site['site_name'] or 'তথ্য নেই'}\n"
            f"🗺 ঠিকানা: {site['address'] or 'তথ্য নেই'}\n"
            f"📌 Lat-Long: {site['latitude']}, {site['longitude']}\n\n"
            "কোন তথ্য বদলাবেন?",
            reply_markup=site_edit_fields_keyboard(),
        )

    @dispatcher.message(SiteManagementFlow.waiting_for_edit_field)
    async def choose_site_edit_field(message: Message, state: FSMContext) -> None:
        field = {
            "জায়গার নাম": "site_name",
            "ঠিকানা": "address",
            "Lat-Long": "coordinates",
        }.get((message.text or "").strip())
        if field is None:
            await message.answer("তালিকা থেকে কোন তথ্য বদলাবেন বাছাই করুন:")
            return
        await state.update_data(edit_field=field)
        await state.set_state(SiteManagementFlow.waiting_for_edit_value)
        prompt = {
            "site_name": "নতুন জায়গার নাম লিখুন:",
            "address": "নতুন ঠিকানা লিখুন:",
            "coordinates": "নতুন Lat-Long লিখুন, যেমন 22.3569, 91.7832:",
        }[field]
        await message.answer(prompt)

    @dispatcher.message(SiteManagementFlow.waiting_for_edit_value)
    async def save_site_edit(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        current = get_site(data["site_code"])
        if current is None:
            await state.clear()
            await message.answer("সাইটটি ডাটাবেসে পাওয়া যায়নি।")
            return
        field = data["edit_field"]
        value = (message.text or "").strip()
        name = current["site_name"] or ""
        address = current["address"] or ""
        latitude = current["latitude"]
        longitude = current["longitude"]
        if field == "site_name":
            if not value or len(value) > 200:
                await message.answer("জায়গার নাম ১ থেকে ২০০ অক্ষরের মধ্যে লিখুন:")
                return
            name = value
        elif field == "address":
            if not value or len(value) > 500:
                await message.answer("ঠিকানা ১ থেকে ৫০০ অক্ষরের মধ্যে লিখুন:")
                return
            address = value
        else:
            values = re.split(r"\s*[,;]\s*", value)
            try:
                if len(values) != 2:
                    raise ValueError
                latitude, longitude = map(float, values)
                if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                    raise ValueError
            except ValueError:
                await message.answer("সঠিক Lat-Long লিখুন, যেমন 22.3569, 91.7832:")
                return
        save_site(data["site_code"], name, address, latitude, longitude)
        await state.clear()
        await message.answer(
            f"✅ সেভ হইছে\n📍 {data['site_code']}\n🏠 {name}\n"
            f"🗺 {address}\n📌 Lat-Long: {latitude}, {longitude}",
            reply_markup=site_management_keyboard(),
        )

    @dispatcher.message(F.text.in_({"➕ চাবি যোগ", "/keyadd"}))
    async def request_key_add(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        await state.set_state(KeyManagementFlow.waiting_for_site_code)
        await message.answer("চাবির সাইট কোড লিখুন:")

    @dispatcher.message(KeyManagementFlow.waiting_for_site_code)
    async def receive_new_key_site_code(message: Message, state: FSMContext) -> None:
        codes = extract_site_queries(message.text or "")
        if len(codes) != 1:
            await message.answer("একটি সঠিক সাইট কোড লিখুন:")
            return
        await state.update_data(site_code=codes[0])
        await state.set_state(KeyManagementFlow.waiting_for_location)
        await message.answer("চাবির অবস্থান লিখুন:")

    @dispatcher.message(KeyManagementFlow.waiting_for_location)
    async def receive_new_key_location(message: Message, state: FSMContext) -> None:
        location = (message.text or "").strip()
        if not location or len(location) > 500:
            await message.answer("চাবির অবস্থান ১ থেকে ৫০০ অক্ষরের মধ্যে লিখুন:")
            return
        await state.update_data(key_location=location)
        await state.set_state(KeyManagementFlow.waiting_for_power)
        await message.answer("চাবির পাওয়ার তথ্য লিখুন:")

    @dispatcher.message(KeyManagementFlow.waiting_for_power)
    async def save_new_key(message: Message, state: FSMContext) -> None:
        power = (message.text or "").strip()
        if not power or len(power) > 500:
            await message.answer("পাওয়ার তথ্য ১ থেকে ৫০০ অক্ষরের মধ্যে লিখুন:")
            return
        data = await state.get_data()
        try:
            save_manual_site_key(data["site_code"], data["key_location"], power)
        except sqlite3.IntegrityError:
            logging.exception("Manual key record conflicts with an existing row.")
            await message.answer("এই সাইটে একই চাবির তথ্য আগে থেকেই আছে। নতুন তথ্য দিন:")
            return
        await state.clear()
        await message.answer(
            f"✅ সেভ হইছে\n🗝 সাইট: {data['site_code']}\n"
            f"📍 অবস্থান: {data['key_location']}\n⚡ পাওয়ার তথ্য: {power}",
            reply_markup=key_management_keyboard(),
        )

    @dispatcher.message(F.text.in_({"✏️ চাবি এডিট", "/keyedit", "/keychange"}))
    async def request_key_edit(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        await state.set_state(KeyManagementFlow.waiting_for_edit_code)
        await message.answer("যে সাইটের চাবি এডিট করবেন তার সাইট কোড লিখুন:")

    @dispatcher.message(KeyManagementFlow.waiting_for_edit_code)
    async def receive_key_edit_code(message: Message, state: FSMContext) -> None:
        codes = extract_site_queries(message.text or "")
        if len(codes) != 1:
            await message.answer("একটি সঠিক সাইট কোড লিখুন:")
            return
        keys = get_site_keys(codes[0])
        if not keys:
            await message.answer("এই সাইটের চাবির তথ্য পাওয়া যায়নি। আবার সাইট কোড লিখুন:")
            return
        key = next((item for item in keys if item["source_sheet"] == "manual"), keys[0])
        location = str(key["board_location"] or "")
        power = str(key["key_details"] or "")
        await state.update_data(
            site_code=key["site_code"],
            key_id=key["id"],
            key_location=location,
            key_power=power,
        )
        await state.set_state(KeyManagementFlow.waiting_for_edit_field)
        await message.answer(
            f"বর্তমান চাবির তথ্য:\n🗝 সাইট: {key['site_code']}\n"
            f"📍 অবস্থান: {location or 'তথ্য নেই'}\n⚡ পাওয়ার তথ্য: {power or 'তথ্য নেই'}\n\n"
            "কোনটি বদলাবেন?",
            reply_markup=key_edit_fields_keyboard(),
        )

    @dispatcher.message(KeyManagementFlow.waiting_for_edit_field)
    async def choose_key_edit_field(message: Message, state: FSMContext) -> None:
        field = {
            "অবস্থান": "key_location",
            "পাওয়ার তথ্য": "key_power",
        }.get((message.text or "").strip())
        if field is None:
            await message.answer("তালিকা থেকে অবস্থান অথবা পাওয়ার তথ্য বাছাই করুন:")
            return
        await state.update_data(edit_field=field)
        await state.set_state(KeyManagementFlow.waiting_for_edit_value)
        await message.answer(
            "নতুন অবস্থান লিখুন:" if field == "key_location" else "নতুন পাওয়ার তথ্য লিখুন:"
        )

    @dispatcher.message(KeyManagementFlow.waiting_for_edit_value)
    async def save_key_edit(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        value = (message.text or "").strip()
        if not value or len(value) > 500:
            await message.answer("তথ্য ১ থেকে ৫০০ অক্ষরের মধ্যে লিখুন:")
            return
        location = data["key_location"]
        power = data["key_power"]
        if data["edit_field"] == "key_location":
            location = value
        else:
            power = value
        try:
            updated = update_site_key(
                data["site_code"],
                location,
                power,
                key_id=data["key_id"],
            )
        except sqlite3.IntegrityError:
            logging.exception("Edited key record conflicts with an existing row.")
            await message.answer("এই একই চাবির তথ্য আগে থেকেই আছে। অন্য তথ্য লিখুন:")
            return
        if not updated:
            await state.clear()
            await message.answer("চাবির তথ্য আর পাওয়া যায়নি।")
            return
        await state.clear()
        await message.answer(
            f"✅ সেভ হইছে\n🗝 সাইট: {data['site_code']}\n"
            f"📍 অবস্থান: {location}\n⚡ পাওয়ার তথ্য: {power}",
            reply_markup=key_management_keyboard(),
        )

    @dispatcher.message(F.text == "🗝 চাবি")
    async def request_key_site_code(message: Message, state: FSMContext) -> None:
        if "admin" not in authenticated_roles.get(message.from_user.id, set()):
            await message.answer("আগে Admin হিসেবে প্রবেশ করুন।", reply_markup=home_keyboard())
            return
        await state.set_state(SiteLookup.waiting_for_site_code)
        await state.update_data(lookup_type="keys")
        await message.answer("যে সাইটের চাবি দেখতে চান, সেই সাইট কোড লিখুন:")

    @dispatcher.message(F.text == "👷 Employee Live")
    async def show_employee_live(message: Message) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await message.answer("আগে Admin হিসেবে প্রবেশ করুন।", reply_markup=home_keyboard())
            return
        await message.answer("⏳ Employee status লোড হচ্ছে...")
        employees = get_live_employees()
        if not employees:
            await message.answer(
                "Employee তালিকা খালি। Master Admin থেকে Employee যোগ করুন।",
                reply_markup=normal_admin_keyboard(),
            )
            return

        buttons = [
            (
                employee["employee_id"],
                employee["full_name"],
                employee_dot(employee),
            )
            for employee in employees[:100]
        ]
        await message.answer(
            f"👷 Employee Live ({len(employees)} জন)\n"
            "নামের বাটনে চাপলে বিস্তারিত দেখা যাবে:",
            reply_markup=employee_list_keyboard(buttons),
        )

    @dispatcher.message(F.text == "🧭 Movement")
    async def show_employee_movement(message: Message) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await message.answer("আগে Admin হিসেবে প্রবেশ করুন।", reply_markup=home_keyboard())
            return
        await message.answer("⏳ Movement data লোড হচ্ছে...")
        employees = get_live_employees()
        if not employees:
            await message.answer("Employee তালিকা খালি।", reply_markup=normal_admin_keyboard())
            return

        visible_employees = employees[:30]
        movement_lines = [
            "🧭 Employee Movement:",
            "নামের বাটনে চাপলে Employee profile দেখা যাবে।",
        ]
        for employee in visible_employees:
            destination = employee["destination_site_code"] or "গন্তব্য নেই"
            origin = (
                f"{employee['latitude']}, {employee['longitude']}"
                if employee["latitude"] is not None
                and employee["longitude"] is not None
                else "লোকেশন পাওয়া যায়নি"
            )
            eta = (
                f"{employee['eta_minutes']} মিনিট"
                if employee["eta_minutes"] is not None
                else "ETA নেই"
            )
            movement_lines.append(
                f"\n{employee_dot(employee)} {employee['full_name']} "
                f"({employee['employee_id']})\n  {origin} → {destination} · {eta}"
            )

        buttons = [
            (
                employee["employee_id"],
                f"{employee['full_name']} → "
                f"{employee['destination_site_code'] or 'গন্তব্য নেই'}",
                employee_dot(employee),
            )
            for employee in employees[:100]
        ]
        await message.answer(
            "\n".join(movement_lines),
            reply_markup=employee_list_keyboard(buttons),
        )

    @dispatcher.callback_query(F.data.startswith("sitekeys:"))
    async def show_inline_site_keys(query: CallbackQuery) -> None:
        code = query.data.partition(":")[2]
        await query.answer()
        keys = get_site_keys(code)
        site = get_site(code)
        place = site["site_name"] if site and site["site_name"] else ""
        if not keys:
            await query.bot.send_message(
                chat_id=query.from_user.id,
                text=f"❌ পাওয়া যায় নাই: {code}",
                reply_markup=normal_admin_keyboard(),
            )
            return
        for item in keys:
            details = str(item["key_details"] or "").strip()
            power_match = re.search(r"APLOY[^,\n]*", details, re.I)
            power = power_match.group(0).strip() if power_match else ""
            if not power and item["source_sheet"] == "manual":
                power = details
            lines = [f"🔑 {code}-এর চাবি"]
            if item["board_location"]:
                lines.append(f"📍 অবস্থান: {item['board_location']}")
            if power:
                lines.append(f"⚡ পাওয়ার: {power}")
            if place:
                lines.append(f"🏠 জায়গা: {place}")
            await query.bot.send_message(
                chat_id=query.from_user.id,
                text="\n".join(lines),
                reply_markup=normal_admin_keyboard(),
            )

    @dispatcher.callback_query(F.data == "back")
    async def inline_back(query: CallbackQuery, state: FSMContext) -> None:
        await query.answer()
        await state.clear()
        stack = menu_stacks.setdefault(query.from_user.id, ["home"])
        if len(stack) > 1:
            stack.pop()
        menu = stack[-1]
        title, keyboard_factory = menu_details[menu]
        await query.bot.send_message(
            chat_id=query.from_user.id,
            text=title,
            reply_markup=keyboard_factory(),
        )

    @dispatcher.callback_query(F.data == "home")
    async def inline_home(query: CallbackQuery, state: FSMContext) -> None:
        await query.answer()
        await state.clear()
        menu_stacks[query.from_user.id] = ["home"]
        await query.bot.send_message(
            chat_id=query.from_user.id,
            text="OPERATION — Home",
            reply_markup=home_keyboard(),
        )

    @dispatcher.callback_query(F.data.startswith("employee:"))
    async def show_employee_details(query: CallbackQuery) -> None:
        if not has_role(query.from_user.id, "admin", authenticated_roles):
            await query.answer(
                translate_text(
                    "Admin প্রবেশ প্রয়োজন।",
                    get_user_language(query.from_user.id),
                ),
                show_alert=True,
            )
            return
        employee_id = query.data.partition(":")[2]
        await query.answer(
            translate_text(
                "⏳ Employee details লোড হচ্ছে...",
                get_user_language(query.from_user.id),
            )
        )
        employee = get_employee(employee_id)
        if employee is None:
            await query.bot.send_message(
                chat_id=query.from_user.id,
                text="Employee পাওয়া যায়নি। তালিকা refresh করে আবার চেষ্টা করুন।",
                reply_markup=normal_admin_keyboard(),
            )
            return

        dot = employee_dot(employee)
        if dot == "⚫":
            status = "অফ ডিউটি"
        elif dot == "🔴":
            status = "GPS/ডাটা অফ অথবা ৩০ মিনিটের বেশি পুরোনো update"
        else:
            status = "অন ডিউটি"

        details = [
            f"{dot} {employee['full_name']} ({employee['employee_id']})",
            f"স্ট্যাটাস: {status}",
        ]
        if employee["latitude"] is not None and employee["longitude"] is not None:
            details.extend(
                [
                    f"লোকেশন: {employee['latitude']}, {employee['longitude']}",
                    "ম্যাপ: https://www.google.com/maps/search/?api=1&query="
                    f"{employee['latitude']},{employee['longitude']}",
                ]
            )
        if employee["destination_site_code"]:
            details.append(f"গন্তব্য সাইট: {employee['destination_site_code']}")
        if employee["eta_minutes"] is not None:
            details.append(f"ETA: {employee['eta_minutes']} মিনিট")
        if employee["work_type"]:
            details.append(f"কাজ: {employee['work_type']}")
        if employee["home_address"]:
            details.append(f"বাসার ঠিকানা: {employee['home_address']}")
        if employee["designation"]:
            details.append(f"পদবি: {employee['designation']}")
        if employee["mobile"]:
            details.append(f"মোবাইল: {employee['mobile']}")
        if employee["battery_percent"] is not None:
            details.append(f"ব্যাটারি: {employee['battery_percent']}%")
        if employee["network_type"]:
            details.append(f"নেটওয়ার্ক: {employee['network_type']}")
        details.append(
            f"Data: {'ON' if employee['data_on'] else 'OFF/অজানা'} | "
            f"GPS: {'ON' if employee['gps_on'] else 'OFF/অজানা'}"
        )

        if employee["updated_at"]:
            try:
                updated_at = datetime.fromisoformat(
                    employee["updated_at"].replace("Z", "+00:00")
                )
                if updated_at.tzinfo is None:
                    updated_at = updated_at.replace(tzinfo=timezone.utc)
                seconds_ago = max(
                    0,
                    int((datetime.now(timezone.utc) - updated_at).total_seconds()),
                )
                details.append(f"শেষ update: {seconds_ago} সেকেন্ড আগে")
            except ValueError:
                details.append("শেষ update-এর সময় সঠিক নয়")
        else:
            details.append("এখনও কোনো live location update পাওয়া যায়নি")

        if employee["photo"]:
            await query.bot.send_photo(
                chat_id=query.from_user.id,
                photo=BufferedInputFile(
                    employee["photo"],
                    filename=f"{employee['employee_id']}-photo.jpg",
                ),
                caption=f"{employee['full_name']} ({employee['employee_id']})",
            )
        await query.bot.send_message(
            chat_id=query.from_user.id,
            text="\n".join(details),
            reply_markup=normal_admin_keyboard(),
        )

    @dispatcher.message(F.text == "📋 কাজের তথ্য")
    async def show_today_tasks(message: Message) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await message.answer("আগে Admin হিসেবে প্রবেশ করুন।", reply_markup=home_keyboard())
            return
        await message.answer("⏳ আজকের কাজের তথ্য লোড হচ্ছে...")
        tasks = get_today_tasks()
        if not tasks:
            await message.answer("আজকের TT/কাজের তথ্য নেই।", reply_markup=normal_admin_keyboard())
            return

        lines = ["📋 আজকের TT/কাজের তথ্য:"]
        for task in tasks:
            lines.append(
                f"\n• {task['task_type'] or 'TT'} — "
                f"{task['full_name'] or task['employee_id'] or 'Employee নেই'}"
                f"\n  {task['description'] or 'বিবরণ নেই'}"
                f"\n  অবস্থা: {task['status']}"
            )
        await message.answer("\n".join(lines), reply_markup=normal_admin_keyboard())

    @dispatcher.message(F.text == "📋 TT Tracker")
    async def show_tt_menu(message: Message) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await message.answer("আগে Admin হিসেবে প্রবেশ করুন।", reply_markup=home_keyboard())
            return
        await send_menu(message, "tt")

    @dispatcher.message(F.text == "📋 আজকের TT")
    async def show_today_tts(message: Message) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await message.answer(
                "Admin password দিয়ে প্রবেশ করুন।",
                reply_markup=home_keyboard(),
            )
            return
        remember_detail_screen(message.from_user.id, "tt")
        tickets = get_today_tts()
        if not tickets:
            await message.answer(
                "আজকের TT নেই।",
                reply_markup=tt_keyboard(),
            )
            return

        assignable = [
            (
                ticket["tt_id"],
                ticket["site_code"],
                ticket["work_type"],
                ticket["full_name"],
                ticket["eta_minutes"],
            )
            for ticket in tickets
            if ticket["status"] in {"open", "assigned", "in_progress"}
        ]
        lines = [
            f"📋 আজকের TT · {datetime.now(BANGLADESH_TIMEZONE).date().isoformat()}:",
        ]
        for ticket in tickets[:30]:
            assignee = ticket["full_name"] or "কর্মী assign হয়নি"
            eta = (
                f"{ticket['eta_minutes']} মিনিট"
                if ticket["eta_minutes"] is not None
                else "ETA নেই"
            )
            lines.append(
                f"\n• TT#{ticket['tt_id']} — {ticket['site_code']} — {ticket['work_type']}\n"
                f"  দায়িত্ব: {assignee} · {eta}"
                + (
                    f"\n  সময়: {ticket['scheduled_time']}"
                    if ticket["scheduled_time"]
                    else f"\n  পাওয়া: {ticket['received_at']}"
                )
                + (
                    f"\n  গ্রুপ: {ticket['source_group_name'] or ticket['source_chat_id']}"
                )
                + (
                    f"\n  প্রেরক: {ticket['sender_name']}"
                    if ticket["sender_name"]
                    else ""
                )
                + (
                    f"\n  অবস্থা: {'✅ শেষ' if ticket['completed_at'] else '⏳ অসম্পন্ন'}"
                )
            )
        if assignable:
            lines.insert(1, "Assign/ETA দিতে চালু TT-তে চাপুন।")
        await message.answer(
            "\n".join(lines),
            reply_markup=tt_list_keyboard(assignable),
        )

    @dispatcher.message(F.text == "🔍 সাইট কোড দিয়া খোঁজো")
    async def request_tt_site_search(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await message.answer(
                "Admin password দিয়ে প্রবেশ করুন।",
                reply_markup=home_keyboard(),
            )
            return
        await begin_tt_site_search(message, state)

    @dispatcher.message(TTTrackerFlow.waiting_for_site_code)
    async def receive_tt_site_search(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await state.clear()
            await message.answer("Admin প্রবেশ প্রয়োজন।", reply_markup=home_keyboard())
            return
        if not is_valid_tt_site_code(message.text or ""):
            await message.answer(
                "সাইট কোড সঠিক নয়। যেমন CTG715 বা CGHTZ03 লিখুন:",
                reply_markup=tt_keyboard(),
            )
            return
        await state.clear()
        await show_tt_site_history(message, message.text or "")

    @dispatcher.message(F.text == "➕ TT ম্যানুয়াল যোগ")
    async def request_manual_tt(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await message.answer(
                "Admin password দিয়ে প্রবেশ করুন।",
                reply_markup=home_keyboard(),
            )
            return
        await begin_manual_tt(message, state)

    @dispatcher.message(TTTrackerFlow.waiting_for_manual_site_code)
    async def receive_manual_tt_site(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await state.clear()
            await message.answer("Admin প্রবেশ প্রয়োজন।", reply_markup=home_keyboard())
            return
        site_code = (message.text or "").strip()
        if not is_valid_tt_site_code(site_code):
            await message.answer(
                "সাইট কোড সঠিক নয়। যেমন CTG715 বা CGHTZ03 লিখুন:",
                reply_markup=tt_keyboard(),
            )
            return
        await state.update_data(manual_site_code=site_code.upper())
        await state.set_state(TTTrackerFlow.waiting_for_manual_time)
        await message.answer(
            "TT আসার সময় লিখুন (HH:MM, যেমন 14:35):",
            reply_markup=tt_keyboard(),
        )

    @dispatcher.message(TTTrackerFlow.waiting_for_manual_time)
    async def receive_manual_tt_time(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await state.clear()
            await message.answer("Admin প্রবেশ প্রয়োজন।", reply_markup=home_keyboard())
            return
        value = (message.text or "").strip()
        try:
            if re.fullmatch(r"\d{1,2}:\d{2}", value):
                parsed = datetime.strptime(value, "%H:%M").time()
                received_at = datetime.combine(
                    datetime.now(BANGLADESH_TIMEZONE).date(),
                    parsed,
                    tzinfo=BANGLADESH_TIMEZONE,
                )
            else:
                received_at = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if received_at.tzinfo is None:
                    received_at = received_at.replace(tzinfo=BANGLADESH_TIMEZONE)
                else:
                    received_at = received_at.astimezone(BANGLADESH_TIMEZONE)
        except ValueError:
            await message.answer(
                "সময় HH:MM লিখুন, যেমন 14:35; অথবা YYYY-MM-DD HH:MM দিন:",
                reply_markup=tt_keyboard(),
            )
            return
        await state.update_data(manual_received_at=received_at.isoformat())
        await state.set_state(TTTrackerFlow.waiting_for_manual_caller)
        await message.answer(
            "কে ফোন বা মেসেজ করে TT জানিয়েছে তার নাম লিখুন:",
            reply_markup=tt_keyboard(),
        )

    @dispatcher.message(TTTrackerFlow.waiting_for_manual_caller)
    async def receive_manual_tt_caller(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await state.clear()
            await message.answer("Admin প্রবেশ প্রয়োজন।", reply_markup=home_keyboard())
            return
        caller = (message.text or "").strip()
        if not caller:
            await message.answer("নাম লিখুন:", reply_markup=tt_keyboard())
            return
        await state.update_data(manual_caller=caller)
        await state.set_state(TTTrackerFlow.waiting_for_manual_issue)
        await message.answer(
            "কি সমস্যা হয়েছে লিখুন:",
            reply_markup=tt_keyboard(),
        )

    @dispatcher.message(TTTrackerFlow.waiting_for_manual_issue)
    async def receive_manual_tt_issue(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await state.clear()
            await message.answer("Admin প্রবেশ প্রয়োজন।", reply_markup=home_keyboard())
            return
        issue = (message.text or "").strip()
        if not issue:
            await message.answer("সমস্যার বিবরণ লিখুন:", reply_markup=tt_keyboard())
            return
        data = await state.get_data()
        try:
            created = await asyncio.to_thread(
                create_manual_tt,
                site_code=data["manual_site_code"],
                received_at=data["manual_received_at"],
                caller=data["manual_caller"],
                issue=issue,
                created_by=str(message.from_user.id),
            )
        except (sqlite3.Error, ValueError):
            logging.exception("Manual TT could not be saved.")
            await state.clear()
            await message.answer(
                "TT সংরক্ষণ হয়নি। ডাটাবেস ও সাইট কোড যাচাই করে আবার চেষ্টা করুন।",
                reply_markup=tt_keyboard(),
            )
            return
        await state.clear()
        remember_detail_screen(message.from_user.id, "tt")
        await message.answer(
            (
                f"✅ Manual TT যোগ হয়েছে\n"
                f"সাইট: {data['manual_site_code']}\n"
                f"সময়: {format_attendance_time(data['manual_received_at'])}\n"
                f"জানিয়েছে: {data['manual_caller']}\n"
                f"সমস্যা: {issue}"
                if created
                else "একই সাইট কোড ও মিনিটে TT আগে থেকেই আছে; duplicate যোগ হয়নি।"
            ),
            reply_markup=tt_keyboard(),
        )

    @dispatcher.message(F.text == "📥 TT Tracker ডাউনলোড")
    async def request_tt_tracker_download(message: Message) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await message.answer(
                "Admin password দিয়ে প্রবেশ করুন।",
                reply_markup=home_keyboard(),
            )
            return
        remember_detail_screen(message.from_user.id, "tt")
        await download_tt_tracker(message)

    @dispatcher.callback_query(F.data.startswith("tt:"))
    async def request_tt_assignment(
        query: CallbackQuery,
        state: FSMContext,
    ) -> None:
        if not has_role(query.from_user.id, "admin", authenticated_roles):
            await query.answer(
                translate_text(
                    "Admin প্রবেশ প্রয়োজন।",
                    get_user_language(query.from_user.id),
                ),
                show_alert=True,
            )
            return
        try:
            tt_id = int(query.data.partition(":")[2])
        except ValueError:
            await query.answer(
                translate_text("TT ID সঠিক নয়।", get_user_language(query.from_user.id)),
                show_alert=True,
            )
            return
        ticket = next(
            (item for item in get_active_tts() if item["tt_id"] == tt_id),
            None,
        )
        if ticket is None:
            await query.answer(
                translate_text(
                    "চালু TT পাওয়া যায়নি।",
                    get_user_language(query.from_user.id),
                ),
                show_alert=True,
            )
            return
        await query.answer()
        await state.update_data(tt_id=tt_id)
        await state.set_state(TTAssignmentFlow.waiting_for_employee_id)
        await query.bot.send_message(
            chat_id=query.from_user.id,
            text=f"{ticket['site_code']} TT-র জন্য Employee ID দিন:",
        )

    @dispatcher.message(TTAssignmentFlow.waiting_for_employee_id)
    async def receive_tt_employee(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await state.clear()
            await message.answer("Admin প্রবেশ প্রয়োজন।")
            return
        employee_id = (message.text or "").strip()
        employee = get_employee(employee_id)
        if employee is None:
            await message.answer("সক্রিয় Employee ID পাওয়া যায়নি। আবার ID লিখুন:")
            return
        await state.update_data(employee_id=employee_id)
        await state.set_state(TTAssignmentFlow.waiting_for_eta)
        await message.answer("ETA মিনিটে লিখুন (০ থেকে ৬০০):")

    @dispatcher.message(TTAssignmentFlow.waiting_for_eta)
    async def receive_tt_eta(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "admin", authenticated_roles):
            await state.clear()
            await message.answer("Admin প্রবেশ প্রয়োজন।")
            return
        eta_text = (message.text or "").strip()
        if not eta_text.isdecimal():
            await message.answer("ETA পূর্ণ মিনিটে লিখুন, যেমন 25:")
            return
        eta_minutes = int(eta_text)
        if not 0 <= eta_minutes <= 600:
            await message.answer("ETA ০ থেকে ৬০০ মিনিটের মধ্যে দিন:")
            return
        flow_data = await state.get_data()
        assigned = assign_tt(
            flow_data["tt_id"],
            flow_data["employee_id"],
            eta_minutes,
        )
        await state.clear()
        await message.answer(
            "TT-তে Employee ও ETA assign হয়েছে।"
            if assigned
            else "TT আর চালু নেই; তালিকা refresh করুন।",
            reply_markup=normal_admin_keyboard(),
        )

    @dispatcher.message(F.text == "🔑 পাসওয়ার্ড পরিবর্তন")
    async def request_password_target(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        await state.set_state(MasterFlow.waiting_for_password_target)
        await message.answer(
            "কোন পাসওয়ার্ড পরিবর্তন করবেন?",
            reply_markup=password_target_keyboard(),
        )

    @dispatcher.message(MasterFlow.waiting_for_password_target)
    async def choose_password_target(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        targets = {
            "🔑 Admin password": "ADMIN_PASSWORD",
            "👷 Employee password": "EMPLOYEE_PASSWORD",
            "🔐 Master Admin password": "MASTER_ADMIN_PASSWORD",
        }
        env_name = targets.get(message.text or "")
        if env_name is None:
            await message.answer(
                "তালিকা থেকে একটি পাসওয়ার্ড নির্বাচন করুন।",
                reply_markup=password_target_keyboard(),
            )
            return
        await state.update_data(password_env_name=env_name)
        await state.set_state(MasterFlow.waiting_for_new_password)
        await message.answer("নতুন পাসওয়ার্ড লিখুন (কমপক্ষে ৮ অক্ষর):")

    @dispatcher.message(MasterFlow.waiting_for_new_password)
    async def save_new_password(message: Message, state: FSMContext) -> None:
        await password_cleanup.delete_password_message(bot, message)
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        data = await state.get_data()
        new_password = message.text or ""
        try:
            update_password(settings, data.get("password_env_name", ""), new_password)
        except ValueError as error:
            await message.answer(str(error) + " আবার লিখুন:")
            return
        await state.clear()
        await message.answer(
            "পাসওয়ার্ড পরিবর্তন হয়েছে। .env ফাইলও আপডেট করা হয়েছে।",
            reply_markup=master_admin_keyboard(),
        )

    @dispatcher.message(F.text == "📊 Excel আপলোড")
    async def request_excel_type(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        await state.set_state(MasterFlow.waiting_for_excel_type)
        await message.answer(
            "কোন ধরনের Excel আপলোড করবেন?",
            reply_markup=excel_type_keyboard(),
        )

    @dispatcher.message(MasterFlow.waiting_for_excel_type)
    async def choose_excel_type(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        import_type = {
            "📍 Site Excel": "sites",
            "🗝 Key Excel": "keys",
        }.get(message.text or "")
        if import_type is None:
            await message.answer(
                "Site Excel অথবা Key Excel নির্বাচন করুন।",
                reply_markup=excel_type_keyboard(),
            )
            return
        await state.update_data(import_type=import_type)
        await state.set_state(MasterFlow.waiting_for_excel_file)
        await message.answer("এখন .xlsx ফাইলটি পাঠান:")

    @dispatcher.message(MasterFlow.waiting_for_excel_file, F.document)
    async def import_uploaded_excel(message: Message, state: FSMContext, bot: Bot) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        document = message.document
        if document is None or not (document.file_name or "").lower().endswith(
            (".xlsx", ".xlsm")
        ):
            await message.answer("শুধু .xlsx বা .xlsm Excel ফাইল দিন।")
            return

        flow_data = await state.get_data()
        import_type = flow_data.get("import_type")
        if import_type not in {"sites", "keys"}:
            await state.clear()
            await message.answer("Excel ধরন নির্বাচন হয়নি। আবার Excel Upload চাপুন।")
            return

        await message.answer("⏳ Excel ফাইল যাচাই ও import হচ্ছে...")
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                excel_path = Path(temp_dir) / "upload.xlsx"
                await bot.download(document.file_id, destination=excel_path)
                initialize_database()
                importer = import_sites if import_type == "sites" else import_keys
                count = await asyncio.to_thread(importer, excel_path)
        except (
            BadZipFile,
            InvalidFileException,
            KeyError,
            OSError,
            TelegramAPIError,
            ValueError,
        ) as error:
            logging.exception("Excel import failed")
            await message.answer(f"Excel ফাইল পড়া যায়নি: {error}")
            return

        await state.clear()
        await message.answer(
            f"Excel ডাটা আমদানি সম্পন্ন। প্রক্রিয়াকৃত রেকর্ড: {count}",
            reply_markup=master_admin_keyboard(),
        )

    @dispatcher.message(MasterFlow.waiting_for_excel_file)
    async def excel_file_required(message: Message) -> None:
        await message.answer("অনুগ্রহ করে .xlsx বা .xlsm ফাইল পাঠান।")

    @dispatcher.message(F.text == "👷 Employee পরিচালনা")
    async def show_employee_management(message: Message) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        await send_menu(message, "employee_management")

    @dispatcher.message(F.text == "➕ Employee যোগ")
    async def request_new_employee(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        await state.set_state(EmployeeManagementFlow.waiting_for_new_employee)
        await message.answer("Employee ID | নাম লিখুন। উদাহরণ: EMP001 | Rahim")

    @dispatcher.message(EmployeeManagementFlow.waiting_for_new_employee)
    async def save_new_employee(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        employee_id, separator, full_name = (message.text or "").partition("|")
        employee_id, full_name = employee_id.strip(), full_name.strip()
        if (
            not separator
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", employee_id)
            or not full_name
            or len(full_name) > 100
        ):
            await message.answer("ফরম্যাট ঠিক নয়। লিখুন: EmployeeID | নাম")
            return
        try:
            add_employee(employee_id, full_name)
        except sqlite3.IntegrityError:
            await message.answer("এই Employee ID আগে থেকেই আছে।")
            return
        await state.clear()
        await message.answer(
            f"Employee যোগ হয়েছে: {employee_id}",
            reply_markup=employee_management_keyboard(),
        )

    @dispatcher.message(F.text == "➖ Employee বাদ")
    async def request_employee_to_remove(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        await state.set_state(EmployeeManagementFlow.waiting_for_employee_to_remove)
        await message.answer("যে Employee বাদ দেবেন, তার ID লিখুন:")

    @dispatcher.message(EmployeeManagementFlow.waiting_for_employee_to_remove)
    async def deactivate_employee(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        employee_id = (message.text or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", employee_id):
            await message.answer("সঠিক Employee ID লিখুন:")
            return
        removed = remove_employee(employee_id)
        await state.clear()
        await message.answer(
            "Employee বাদ দেওয়া হয়েছে।"
            if removed
            else "সক্রিয় Employee ID পাওয়া যায়নি।",
            reply_markup=employee_management_keyboard(),
        )

    @dispatcher.message(F.text == "🪪 Employee তথ্য/ছবি")
    async def request_employee_profile(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        await state.set_state(EmployeeManagementFlow.waiting_for_profile_employee_id)
        await message.answer("যে সক্রিয় Employee-র তথ্য দেবেন, তার ID লিখুন:")

    @dispatcher.message(EmployeeManagementFlow.waiting_for_profile_employee_id)
    async def choose_employee_profile(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        employee_id = (message.text or "").strip()
        if get_employee(employee_id) is None:
            await message.answer("সক্রিয় Employee ID পাওয়া যায়নি। আবার ID লিখুন:")
            return
        await state.update_data(employee_id=employee_id)
        await state.set_state(EmployeeManagementFlow.waiting_for_profile_details)
        await message.answer(
            "বাসার ঠিকানা | পদবি | মোবাইল লিখুন।\n"
            "উদাহরণ: Agrabad, Chattogram | Technician | +8801XXXXXXXXX"
        )

    @dispatcher.message(EmployeeManagementFlow.waiting_for_profile_details)
    async def save_employee_profile_details(
        message: Message,
        state: FSMContext,
    ) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        address, separator, remaining = (message.text or "").partition("|")
        designation, second_separator, mobile = remaining.partition("|")
        address, designation, mobile = (
            address.strip(),
            designation.strip(),
            mobile.strip(),
        )
        if (
            not separator
            or not second_separator
            or not address
            or len(address) > 500
            or not designation
            or len(designation) > 100
            or not re.fullmatch(r"[+0-9()\-\s]{6,24}", mobile)
        ):
            await message.answer(
                "তথ্য সঠিক নয়। ঠিকানা | পদবি | মোবাইল ফরম্যাটে আবার লিখুন:"
            )
            return
        data = await state.get_data()
        if not update_employee_profile(
            data["employee_id"],
            address,
            designation,
            mobile,
        ):
            await state.clear()
            await message.answer("Employee আর সক্রিয় নেই।")
            return
        await state.set_state(EmployeeManagementFlow.waiting_for_employee_photo)
        await message.answer("এখন Employee-র ছবি পাঠান, অথবা বাদ দিতে /skip লিখুন:")

    @dispatcher.message(EmployeeManagementFlow.waiting_for_employee_photo, F.photo)
    async def save_employee_photo(
        message: Message,
        state: FSMContext,
        bot: Bot,
    ) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        photo = message.photo[-1] if message.photo else None
        if photo is None or (photo.file_size or 0) > 5 * 1024 * 1024:
            await message.answer("ছবিটি ৫ MB-এর মধ্যে হতে হবে। আবার ছবি দিন বা /skip লিখুন:")
            return
        photo_buffer = BytesIO()
        try:
            await bot.download(photo.file_id, destination=photo_buffer)
        except (OSError, TelegramAPIError) as error:
            logging.exception("Employee photo download failed")
            await message.answer(f"ছবি ডাউনলোড করা যায়নি: {error}")
            return
        photo_data = photo_buffer.getvalue()
        if len(photo_data) > 5 * 1024 * 1024:
            await message.answer("ছবিটি ৫ MB-এর মধ্যে হতে হবে। অন্য ছবি দিন বা /skip লিখুন:")
            return
        data = await state.get_data()
        if not set_employee_photo(data["employee_id"], photo_data):
            await state.clear()
            await message.answer("Employee আর সক্রিয় নেই।")
            return
        await state.clear()
        await message.answer(
            "Employee-র তথ্য ও ছবি সংরক্ষিত হয়েছে।",
            reply_markup=employee_management_keyboard(),
        )

    @dispatcher.message(EmployeeManagementFlow.waiting_for_employee_photo)
    async def employee_photo_or_skip(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        if (message.text or "").strip().lower() == "/skip":
            await state.clear()
            await message.answer(
                "ব্যক্তিগত তথ্য সংরক্ষিত হয়েছে; ছবি বাদ দেওয়া হয়েছে।",
                reply_markup=employee_management_keyboard(),
            )
            return
        await message.answer("ছবি পাঠান অথবা /skip লিখুন।")

    @dispatcher.message(F.text == "🏢 অফিসের অবস্থান")
    async def request_office_location(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        current_location = get_office_location()
        current_text = (
            f"\nবর্তমান Lat/Long: {current_location[0]}, {current_location[1]}"
            if current_location
            else ""
        )
        await state.set_state(MasterFlow.waiting_for_office_location)
        await message.answer(
            "অফিসের latitude, longitude লিখুন। উদাহরণ: 22.3569, 91.7832"
            + current_text
        )

    @dispatcher.message(MasterFlow.waiting_for_office_location)
    async def save_office_location(message: Message, state: FSMContext) -> None:
        if not has_role(message.from_user.id, "master_admin", authenticated_roles):
            await state.clear()
            await message.answer("Master Admin প্রবেশ প্রয়োজন।")
            return
        values = (message.text or "").split(",")
        try:
            if len(values) != 2:
                raise ValueError
            latitude, longitude = map(float, values)
            if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                raise ValueError
        except ValueError:
            await message.answer("Lat, Long সঠিকভাবে লিখুন, যেমন: 22.3569, 91.7832")
            return
        set_office_location(latitude, longitude)
        await state.clear()
        await message.answer(
            f"অফিসের অবস্থান সংরক্ষিত: {latitude}, {longitude}",
            reply_markup=master_admin_keyboard(),
        )

    logging.info("Telegram bot setup complete; starting long polling.")
    try:
        commands = [
            BotCommand(command="start", description="Main Menu"),
            BotCommand(command="back", description="আগের মেনু"),
            BotCommand(command="home", description="Main Menu"),
            BotCommand(command="admin", description="Admin login"),
            BotCommand(command="masteradmin", description="Master Admin login"),
            BotCommand(command="employee", description="Employee login"),
            BotCommand(command="language", description="ভাষা বাছাই"),
            BotCommand(command="site", description="সাইট খুঁজুন"),
            BotCommand(command="key", description="চাবি খুঁজুন"),
            BotCommand(command="find", description="সাইটের সব তথ্য"),
            BotCommand(command="tt", description="TT তালিকা"),
            BotCommand(command="attendance", description="Attendance মেনু"),
            BotCommand(command="sitecodeadd", description="সাইট কোড যোগ"),
            BotCommand(command="sitecodeedit", description="সাইট কোড এডিট"),
            BotCommand(command="keyadd", description="চাবি যোগ"),
            BotCommand(command="keyedit", description="চাবি এডিট"),
            BotCommand(command="keychange", description="চাবি পরিবর্তন"),
            BotCommand(command="passwordchange", description="পাসওয়ার্ড পরিবর্তন"),
            BotCommand(command="excelupload", description="Excel আপলোড"),
            BotCommand(command="whatsappconnect", description="WhatsApp Connect"),
            BotCommand(command="ttstatus", description="TT Live Status"),
            BotCommand(command="ttstop", description="TT Status বন্ধ"),
            BotCommand(command="ttexport", description="TT Excel রিপোর্ট"),
            BotCommand(command="ttsite", description="সাইট কোড দিয়ে TT খোঁজ"),
            BotCommand(command="ttmanual", description="Manual TT যোগ"),
            BotCommand(command="ttdownload", description="TT Tracker ডাউনলোড"),
        ]
        await bot.set_my_commands(commands)
        await bot.set_my_commands(
            [
                BotCommand(
                    command=command.command,
                    description=translate_text(command.description, "en"),
                )
                for command in commands
            ],
            language_code="en",
        )
        for name, description in (
            ("ai", "AI Chat"), ("monitor", "Monitor"), ("download", "Site Database ডাউনলোড"), ("logout", "Logout"),
            ("whatsappstatus", "WhatsApp Status"), ("employees", "Employee তালিকা"),
        ):
            commands.append(BotCommand(command=name, description=description))
        await bot.set_my_commands(commands)
        watcher = asyncio.create_task(wa_bridge.watch(bot))
        if (wa_bridge.session_dir() / "creds.json").is_file():
            await wa_bridge.start()  # আগে স্ক্যান করা থাকলে বট চালুর পরে নিজে কানেক্ট
        try:
            await dispatcher.start_polling(bot)
        finally:
            watcher.cancel()
            await wa_bridge.stop()
            await web_runner.cleanup()
    finally:
        for user_id in tuple(set(tt_status_tasks) | set(tt_status_messages)):
            await stop_tt_status(user_id)
        await status_bot.session.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
