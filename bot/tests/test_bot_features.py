import asyncio
import json
import os
import re
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import date, datetime, timezone
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiogram.methods import SendMessage
from aiogram.types import Chat, Message
from openpyxl import Workbook
from PIL import Image
from app import ai_chat, attendance_worker, config, database, employee_sync_worker, tt_worker
from app import import_excel
from app import sitebook
from app import tt_tracking_worker
from app import tt_extractor
from app import wa_bridge
from app import whatsapp_qr
from app.localization import (
    LocalizationRequestMiddleware,
    translate_button_input,
    translate_markup,
    translate_text,
)
from app.config import Settings
from app.keyboards import (
    admin_keyboard,
    attendance_keyboard,
    employee_admin_keyboard,
    employee_list_keyboard,
    home_keyboard,
    master_admin_keyboard,
    normal_admin_keyboard,
    tt_keyboard,
    tt_list_keyboard,
)
from app.main import (
    BotMessageMiddleware,
    decorate_bot_text,
    employee_dot,
    haversine_km,
    extract_site_queries,
)
from app.operation import EmployeeHistoryMiddleware, admin_menu, new_user_menu
from app.tt_parser import format_tt_notification, parse_tt_message
from app.tt_reporting import generate_tt_export


TT_SAMPLE_ONE = """@MD SOHEL RANA Bhai, Please send PGR team at following sites
CTG0755
CTG0080
CTG0329"""

TT_SAMPLE_TWO = """@MD SOHEL RANA Bhai, Please send PGR team at following sites
CTG0076
CTG1157
CTG0185"""


class BotFeatureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_database_path = os.environ.get("DATABASE_PATH")
        os.environ["DATABASE_PATH"] = str(Path(self.temp_dir.name) / "test.sqlite3")
        database.initialize_database()

    def tearDown(self) -> None:
        if self.previous_database_path is None:
            os.environ.pop("DATABASE_PATH", None)
        else:
            os.environ["DATABASE_PATH"] = self.previous_database_path
        self.temp_dir.cleanup()

    def parse_sample(self, text: str, message_id: str = "message-1"):
        return parse_tt_message(
            text,
            source_chat_id="group-jid",
            source_message_id=message_id,
            source_sender_id="sender-jid",
            sender_name="MD SOHEL RANA",
            source_group_name="PGR Operations",
            received_at="2025-06-30T12:30:00+00:00",
        )

    def test_bulk_site_query_normalization(self) -> None:
        self.assertEqual(
            extract_site_queries(
                "CTG715\nCTG1186\nCTG_X1186\n715\nctg0715, CTG9999"
            ),
            ["CTG715", "CTG1186", "CTG9999"],
        )

    def test_tt_parser_accepts_suffixed_ctg_codes(self) -> None:
        records = parse_tt_message(
            "PGR CTG_X1186 and CTG715",
            source_chat_id="group",
            source_message_id="msg",
            source_sender_id="sender",
            sender_name="Sender",
            source_group_name="PGR Group",
            received_at="2025-06-30T12:30:00+00:00",
        )
        self.assertEqual(
            [record.site_code for record in records],
            ["CTG1186", "CTG715"],
        )

    def test_tt_parser_accepts_tracker_prefixes_and_preserves_group_role(self) -> None:
        records = parse_tt_message(
            "Trouble Ticket CGHTZ03 and CGKTL0003",
            source_chat_id="group",
            source_message_id="msg",
            source_sender_id="sender",
            sender_name="Sender",
            source_group_name="Metro",
            received_at="2025-06-30T12:30:00+00:00",
            source_group_role="metro",
        )
        self.assertEqual(
            [record.site_code for record in records],
            ["CGHTZ03", "CGKTL0003"],
        )
        self.assertTrue(all(record.source_group_role == "metro" for record in records))
        self.assertTrue(all("Trouble Ticket" in record.issue for record in records))
        pga = self.parse_sample("PGA CTG0001")
        self.assertEqual(pga[0].work_type, "PGA")
        self.assertEqual(self.parse_sample("TT CGMAB1")[0].site_code, "CGMAB1")

    def test_user_language_is_persistent(self) -> None:
        self.assertEqual(database.get_user_language(12345), "en")
        database.set_user_language(12345, "en")
        self.assertEqual(database.get_user_language(12345), "en")

    def test_find_table_preserves_excel_values_and_normalizes_variant_codes(self) -> None:
        workbook_path = Path(self.temp_dir.name) / "sites.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(list(sitebook.HEADERS.values()))
        sheet.append(["CTG_X0518", "Abloy_116+76 CSY", "2.2", 22.35, 91.78, "", "", ""])
        sheet.append(["CTG_Y0518", "Second profile [A-2]", "1.10", 22.35123456789, 91.78123456789, "", "", ""])
        sheet.append(["CTG_Y0748", "Outdoor Cabinet key + 81 CUF", "1.7", 22.36, 91.79, "", "", ""])
        sheet.append(["CTG_Z0330", "Abloy_212+SAIF 10", 1.1, 22.37, 91.8, "", "", ""])
        sheet["C5"].number_format = "0.00"
        sheet.append(["CTG_A0991", "Other letter", "3.4", 22.4, 91.9, "", "", ""])
        workbook.save(workbook_path)
        workbook.close()

        with patch.object(sitebook, "workbook_path", return_value=workbook_path):
            sitebook._cache = None
            result = sitebook.find_table("ctg_x0518 0748 0330")
            missing = sitebook.find_table("CTG_B0991")
            images = sitebook.find_table_images("ctg_x0518 0748 0330", rows_per_image=2)

        self.assertEqual(result.count("Site Code"), 1)
        self.assertIn("CTG_X0518", result)
        self.assertIn("CTG_Y0518", result)
        self.assertIn("CTG_Y0748", result)
        self.assertNotIn("CTG0518", result)
        self.assertIn("Abloy_116+76 CSY", result)
        self.assertIn("Second profile [A-2]", result)
        self.assertIn("1.7", result)
        self.assertIn("1.10", result)
        self.assertNotIn("LatLong", result)

        self.assertIn("CTG_B0991", missing)
        self.assertIn("Not Found", missing)
        self.assertNotIn("Other letter", missing)
        self.assertEqual(len(images), 2)
        with Image.open(BytesIO(images[0])) as preview:
            self.assertEqual(preview.format, "PNG")
            self.assertLessEqual(preview.width, 1200)

    def test_find_table_returns_exact_requested_seed_rows(self) -> None:
        with patch.object(sitebook, "workbook_path", return_value=sitebook.SEED):
            sitebook._cache = None
            result = sitebook.find_table("CTG345 CTG0351 CTG0907 CTG355")

        rows = [
            tuple(cell.strip() for cell in line.split(" | "))
            for line in result.splitlines()[2:]
        ]
        self.assertEqual(
            rows,
            [
                ("CTG0345", "AT Key Collect from Airtel Office", ""),
                ("CTG_X0351", "Abloy_212+21 GOL", "1.9"),
                (
                    "CTG_X0907",
                    "Abloy-212,CN , ,78604,15 BJZ(LOCK) KIKO",
                    "1.4",
                ),
                ("CTG_B0355", "54 GEM+APM30", "2.3"),
            ],
        )

    def test_employee_chat_history_is_scoped_to_employee_id(self) -> None:
        database.record_employee_chat_history("EMP001", 12345, 10, "input", "CTG345")
        database.record_employee_chat_history("EMP001", 12345, 11, "output", "site result")
        database.record_employee_chat_history("EMP002", 12345, 12, "input", "CTG999")
        with database.connect() as connection:
            connection.execute(
                "INSERT INTO sessions (user_id, employee_id, roles) VALUES (?,?,?)",
                (12345, "EMP002", "employee"),
            )

        first_employee = database.get_employee_chat_history("EMP001")
        second_employee = database.get_employee_chat_history("EMP002")

        self.assertEqual(database.get_logged_in_employee_id(12345), "EMP002")
        self.assertEqual(
            [(row["direction"], row["content"]) for row in reversed(first_employee)],
            [("input", "CTG345"), ("output", "site result")],
        )
        self.assertEqual(
            [(row["direction"], row["content"]) for row in second_employee],
            [("input", "CTG999")],
        )
        self.assertEqual(
            database.get_employee_chat_message_ids("EMP001", 12345),
            [11, 10],
        )
        self.assertEqual(
            database.get_employee_chat_message_ids("EMP002", 12345),
            [12],
        )

    def test_employee_input_middleware_records_only_authenticated_employee_input(self) -> None:
        message = Message(
            message_id=21,
            date=datetime.now(timezone.utc),
            chat=Chat(id=12345, type="private"),
            from_user={"id": 12345, "is_bot": False, "first_name": "Employee"},
            text="CTG345",
        )
        state = AsyncMock()
        state.get_state.return_value = "Op:site"

        async def handler(_event, _data):
            return None

        asyncio.run(
            EmployeeHistoryMiddleware({12345: "EMP001"})(
                handler, message, {"state": state}
            )
        )

        state.get_state.return_value = "Op:password"
        message = message.model_copy(
            update={"message_id": 22, "text": "password value"}
        )
        asyncio.run(
            EmployeeHistoryMiddleware({12345: "EMP001"})(
                handler, message, {"state": state}
            )
        )

        records = database.get_employee_chat_history("EMP001")
        self.assertEqual(
            [(row["direction"], row["content"]) for row in records],
            [("input", "CTG345")],
        )

    def test_ai_response_prompt_uses_selected_language(self) -> None:
        response = (
            b'{"candidates":[{"content":{"parts":[{"text":"OK"}]}}]}'
        )
        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "test-key",
                    "GEMINI_MODEL": "gemini-2.5-flash-lite",
                },
            ),
            patch(
                "app.ai_chat.urllib.request.urlopen",
                side_effect=lambda *_args, **_kwargs: BytesIO(response),
            ) as request,
        ):
            ai_chat.ask_gemini("question", "context", "en")
            english_prompt = json.loads(request.call_args.args[0].data)["contents"][0]["parts"][0]["text"]
            ai_chat.ask_gemini("question", "context", "bn")
            bengali_prompt = json.loads(request.call_args.args[0].data)["contents"][0]["parts"][0]["text"]

        self.assertIn("in English", english_prompt)
        self.assertIn("in Bangla", bengali_prompt)
        gemini_request = request.call_args.args[0]
        self.assertIn(
            "/models/gemini-3.5-flash-lite:generateContent",
            gemini_request.full_url,
        )
        self.assertEqual(gemini_request.get_header("X-goog-api-key"), "test-key")

    def test_home_menus_move_attendance_database_and_keys_into_submenus(self) -> None:
        home_labels = [button.text for row in admin_menu().keyboard for button in row]
        new_user_labels = [
            button.text for row in new_user_menu().keyboard for button in row
            if button.text not in {"⬅️ Back", "🏠 Home"}
        ]
        employee_labels = [
            button.text for row in employee_admin_keyboard().keyboard for button in row
        ]
        on_call_labels = [
            button.text
            for row in translate_markup(normal_admin_keyboard(), "en").keyboard
            for button in row
        ]
        master_labels = [
            button.text
            for row in translate_markup(master_admin_keyboard(), "en").keyboard
            for button in row
        ]

        self.assertIn("🛠 ON-CALL", home_labels)
        self.assertIn("👷 Employee", home_labels)
        self.assertNotIn("🗝 চাবি", home_labels)
        self.assertNotIn("📋 Attendance", home_labels)
        self.assertNotIn("📥 Site Database ডাউনলোড", home_labels)
        self.assertEqual(new_user_labels, ["📍 সাইট সার্চ", "🚪 Logout"])
        self.assertIn("📋 Attendance", employee_labels)
        self.assertIn("🗝 Keys", on_call_labels)
        self.assertIn("📋 TT Tracker", on_call_labels)
        self.assertIn("📥 Download Site Database", master_labels)
        self.assertIn("🛠 ON-CALL", [
            button.text
            for row in translate_markup(admin_keyboard(), "en").keyboard
            for button in row
        ])

    def test_whatsapp_start_is_serialized_and_disconnect_flaps_are_not_announced(self) -> None:
        async def verify_start_lock():
            calls = []

            class Process:
                returncode = None

            async def create_process(*args, **kwargs):
                await asyncio.sleep(0)
                calls.append((args, kwargs))
                return Process()

            with (
                patch.object(wa_bridge, "_process", None),
                patch.object(wa_bridge, "_wanted", False),
                patch.object(
                    wa_bridge,
                    "BRIDGE_STATUS_PATH",
                    Path(self.temp_dir.name) / "bridge-status.json",
                ),
                patch.object(
                    wa_bridge.asyncio,
                    "create_subprocess_exec",
                    side_effect=create_process,
                ),
            ):
                await asyncio.gather(wa_bridge.start(), wa_bridge.start())
            self.assertEqual(len(calls), 1)

        class FakeBot:
            def __init__(self):
                self.messages = []

            async def send_message(self, chat_id, text):
                self.messages.append((chat_id, text))

        async def verify_notifications():
            sleeps = 0

            async def stop_after_four_ticks(_delay):
                nonlocal sleeps
                sleeps += 1
                if sleeps > 4:
                    raise asyncio.CancelledError

            bot = FakeBot()
            with (
                patch.object(
                    wa_bridge,
                    "status",
                    side_effect=["connected", "disconnected", "connected", "connected"],
                ),
                patch.object(wa_bridge, "running", return_value=False),
                patch.object(wa_bridge, "_wanted", False),
                patch.object(
                    wa_bridge,
                    "_qr_chats",
                    {123: asyncio.get_running_loop().time() + 300},
                ),
                patch.object(wa_bridge.asyncio, "sleep", side_effect=stop_after_four_ticks),
            ):
                try:
                    await wa_bridge.watch(bot)
                except asyncio.CancelledError:
                    pass
            return bot.messages

        asyncio.run(verify_start_lock())
        messages = asyncio.run(verify_notifications())
        self.assertEqual(len(messages), 1)
        self.assertIn("WhatsApp কানেক্ট হইছে", messages[0][1])

    def test_whatsapp_qr_is_available_only_while_fresh(self) -> None:
        status_path = Path(self.temp_dir.name) / "whatsapp-status.json"
        qr_path = Path(self.temp_dir.name) / "whatsapp-qr.png"
        qr_path.write_bytes(b"test QR image")
        status_path.write_text(
            json.dumps({"status": "qr", "qr_generated_at": 100}),
            encoding="utf-8",
        )

        with (
            patch.object(whatsapp_qr, "BRIDGE_STATUS_PATH", status_path),
            patch.object(whatsapp_qr, "QR_IMAGE_PATH", qr_path),
        ):
            self.assertEqual(whatsapp_qr.load_whatsapp_qr(now=119), ("qr", qr_path))
            self.assertEqual(whatsapp_qr.load_whatsapp_qr(now=121), ("expired", None))

    def test_whatsapp_qr_reports_connected_state_without_an_image(self) -> None:
        status_path = Path(self.temp_dir.name) / "whatsapp-status.json"
        status_path.write_text(
            json.dumps({"status": "connected"}),
            encoding="utf-8",
        )

        with patch.object(whatsapp_qr, "BRIDGE_STATUS_PATH", status_path):
            self.assertEqual(whatsapp_qr.load_whatsapp_qr(), ("connected", None))

    def test_whatsapp_qr_reports_bridge_startup_and_disconnect_states(self) -> None:
        status_path = Path(self.temp_dir.name) / "whatsapp-status.json"

        with patch.object(whatsapp_qr, "BRIDGE_STATUS_PATH", status_path):
            for status in ("starting", "disconnected"):
                with self.subTest(status=status):
                    status_path.write_text(
                        json.dumps({"status": status}),
                        encoding="utf-8",
                    )
                    self.assertEqual(whatsapp_qr.load_whatsapp_qr(), (status, None))

    def test_dashboard_counts_and_employee_deactivation(self) -> None:
        self.assertEqual(database.dashboard_counts(), (0, 0, 0))
        database.add_employee("EMP001", "Test Employee")
        self.assertEqual(database.dashboard_counts(), (1, 0, 0))
        self.assertTrue(database.remove_employee("EMP001"))
        self.assertEqual(database.dashboard_counts(), (0, 0, 0))
        self.assertFalse(database.remove_employee("EMP001"))

    def test_dashboard_status_counts_active_duty_tt_and_gps_issues(self) -> None:
        database.add_employee("EMP001", "Test Employee")
        self.assertEqual(database.dashboard_status_counts(), (0, 0, 0))
        with database.connect() as connection:
            connection.execute(
                """
                UPDATE employees
                SET is_on_duty = 1, gps_on = 0, data_on = 1, updated_at = ?
                WHERE employee_id = ?
                """,
                (datetime.now(timezone.utc).isoformat(), "EMP001"),
            )
        self.assertEqual(database.dashboard_status_counts(), (1, 0, 1))

        database.ingest_tt_records(self.parse_sample("PGR CTG0555"))
        self.assertEqual(database.dashboard_status_counts(), (1, 1, 1))

    def test_authenticated_admin_chat_is_saved_for_tt_notifications(self) -> None:
        database.register_admin_notification_chat(12345, 67890)
        database.register_admin_notification_chat(12345, 67890)
        self.assertEqual(database.get_admin_notification_chats(), [67890])

    def test_bot_messages_keep_history_and_add_helpful_icon(self) -> None:
        self.assertEqual(decorate_bot_text("আবার চেষ্টা করুন"), "ℹ️ আবার চেষ্টা করুন")
        self.assertEqual(decorate_bot_text("📍 Site"), "📍 Site")
        middleware = BotMessageMiddleware()
        calls = []
        next_message_id = 14

        async def make_request(_bot, method):
            nonlocal next_message_id
            calls.append(method)
            next_message_id += 1
            return Message(
                message_id=next_message_id,
                date=datetime.now(timezone.utc),
                chat=Chat(id=67890, type="private"),
                text=getattr(method, "text", None),
            )

        first = asyncio.run(
            middleware(
                make_request,
                None,
                SendMessage(
                    chat_id=67890,
                    text="প্রথম Screen",
                    reply_markup=home_keyboard(),
                ),
            )
        )
        second = asyncio.run(
            middleware(
                make_request,
                None,
                SendMessage(
                    chat_id=67890,
                    text="পরের Screen",
                    reply_markup=home_keyboard(),
                ),
            )
        )

        self.assertNotEqual(first.message_id, second.message_id)
        self.assertIsInstance(calls[0], SendMessage)
        self.assertIsInstance(calls[1], SendMessage)
        self.assertEqual(calls[0].text, "ℹ️ প্রথম Screen")
        self.assertEqual(calls[1].text, "ℹ️ পরের Screen")

    def test_bot_output_history_uses_authenticated_employee_id(self) -> None:
        middleware = BotMessageMiddleware({67890: "EMP001"})

        async def make_request(_bot, method):
            return Message(
                message_id=15,
                date=datetime.now(timezone.utc),
                chat=Chat(id=67890, type="private"),
                text=method.text,
            )

        asyncio.run(
            middleware(make_request, None, SendMessage(chat_id=67890, text="Site result"))
        )

        records = database.get_employee_chat_history("EMP001")
        self.assertEqual(
            [(row["direction"], row["content"]) for row in records],
            [("output", "ℹ️ Site result")],
        )

    def test_english_language_translates_replies_and_buttons(self) -> None:
        database.set_user_language(12345, "en")
        self.assertEqual(
            translate_text("Admin পাসওয়ার্ড লিখুন:", "en"),
            "Enter the Admin password:",
        )
        self.assertEqual(
            translate_text(
                "WhatsApp bridge disconnected। Render logs-এ whatsapp-bridge process ও connection error দেখুন।",
                "en",
            ),
            "WhatsApp bridge disconnected. Check the Render logs for the whatsapp-bridge process and connection errors.",
        )
        self.assertEqual(
            translate_text("❌ পাওয়া যায় নাই: CTG518", "en"),
            "❌ Not found: CTG518",
        )
        self.assertEqual(
            translate_text("Admin পাসওয়ার্ড লিখুন:", "bn"),
            "Admin পাসওয়ার্ড লিখুন:",
        )
        self.assertEqual(translate_text("CTG০৫১৮ · চাবি ১২", "bn"), "CTG0518 · চাবি 12")
        self.assertEqual(translate_button_input("📍 Sites"), "📍 সাইট")
        self.assertEqual(translate_button_input("Bengali"), "বাংলা")

        markup = translate_markup(normal_admin_keyboard(), "en")
        labels = [button.text for row in markup.keyboard for button in row]
        self.assertIn("📍 Sites", labels)
        self.assertIn("📋 Work details", labels)
        self.assertEqual(labels[-2:], ["⬅️ Back", "🏠 Home"])
        self.assertFalse(any(re.search(r"[\u0980-\u09ff]", label) for label in labels))

        calls = []

        async def make_request(_bot, method):
            calls.append(method)
            return method

        asyncio.run(
            LocalizationRequestMiddleware()(
                make_request,
                None,
                SendMessage(chat_id=12345, text="Master Admin পাসওয়ার্ড লিখুন:"),
            )
        )
        self.assertEqual(calls[0].text, "Enter the Master Admin password:")

    def test_live_status_uses_duty_gps_and_update_age(self) -> None:
        database.add_employee("EMP001", "Test Employee")
        employee = database.get_live_employees()[0]
        self.assertEqual(employee_dot(employee), "⚫")

        with database.connect() as connection:
            connection.execute(
                """
                UPDATE employees
                SET is_on_duty = 1, gps_on = 1, data_on = 1, updated_at = ?
                WHERE employee_id = ?
                """,
                (datetime.now(timezone.utc).isoformat(), "EMP001"),
            )
        self.assertEqual(employee_dot(database.get_live_employees()[0]), "🟢")

        with database.connect() as connection:
            connection.execute(
                "UPDATE employees SET gps_on = 0 WHERE employee_id = ?",
                ("EMP001",),
            )
        self.assertEqual(employee_dot(database.get_live_employees()[0]), "🔴")

    def test_office_location_and_distance(self) -> None:
        database.set_office_location(22.3, 91.8)
        self.assertEqual(database.get_office_location(), (22.3, 91.8))
        self.assertEqual(haversine_km(22.3, 91.8, 22.3, 91.8), 0)

    def test_manual_site_and_key_changes_share_excel_tables(self) -> None:
        with database.connect() as connection:
            connection.execute(
                """
                INSERT INTO sites (
                    site_code, site_name, address, latitude, longitude, source_sheet
                ) VALUES ('CTG_X0715', 'Old name', 'Old address', 22.3, 91.8, 'Sites')
                """
            )
        database.save_site("CTG715", "New name", "New address", 22.4, 91.9)
        site = database.get_site("CTG0715")
        self.assertEqual(site["site_name"], "New name")
        self.assertEqual(site["address"], "New address")
        self.assertEqual(site["site_code"], "CTG_X0715")
        with database.connect() as connection:
            site_count = connection.execute("SELECT COUNT(*) FROM sites").fetchone()[0]
        self.assertEqual(site_count, 1)

        database.save_manual_site_key("CTG715", "Control room", "APLOY 10 kW")
        key = database.get_site_keys("CTG0715")[0]
        self.assertEqual(key["board_location"], "Control room")
        self.assertEqual(key["key_details"], "APLOY 10 kW")
        self.assertTrue(
            database.update_site_key(
                key["site_code"],
                "Security desk",
                "APLOY 15 kW",
                key_id=key["id"],
            )
        )
        updated = next(
            item for item in database.get_site_keys("CTG715")
            if item["source_sheet"] == "manual"
        )
        self.assertEqual(updated["board_location"], "Security desk")
        self.assertEqual(updated["key_details"], "APLOY 15 kW")

        with database.connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO site_keys (site_code, key_details, board_location, source_sheet)
                VALUES ('CTG0715', 'Imported power', 'Imported location', 'Excel')
                """
            )
            imported_key_id = cursor.lastrowid
        self.assertTrue(
            database.update_site_key(
                "CTG715",
                "Edited imported location",
                "Edited imported power",
                key_id=imported_key_id,
            )
        )
        imported_key = next(
            item for item in database.get_site_keys("CTG715")
            if item["id"] == imported_key_id
        )
        self.assertEqual(imported_key["source_sheet"], "Excel")
        self.assertEqual(imported_key["board_location"], "Edited imported location")

    def test_startup_site_import_adds_missing_sites_without_overwriting_edits(self) -> None:
        workbook_path = Path(self.temp_dir.name) / "sites.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Sites"
        sheet.append(
            [
                "Generic ID",
                "2G Site code",
                "4G site code",
                "Address",
                "LAT",
                "LONG",
                "O&M Office",
                "District",
                "Thana",
            ]
        )
        sheet.append(
            [
                "New site",
                "CTG1180",
                None,
                "New address",
                22.3,
                91.8,
                "Chattogram",
                "Chattogram",
                "Panchlaish",
            ]
        )
        sheet.append(
            [
                "Old workbook name",
                None,
                "CTG_X0715",
                "Old workbook address",
                22.4,
                91.9,
                "Chattogram",
                "Chattogram",
                "Panchlaish",
            ]
        )
        workbook.save(workbook_path)

        with database.connect() as connection:
            connection.executemany(
                """
                INSERT INTO sites (
                    site_code, site_name, address, latitude, longitude, district,
                    thana, source_sheet
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        "CTG_X0001",
                        "Existing site",
                        "Existing address",
                        22.5,
                        91.7,
                        "Chattogram",
                        "Panchlaish",
                        "Sites",
                    ),
                    (
                        "CTG_X0715",
                        "Admin-edited name",
                        "Admin-edited address",
                        22.6,
                        91.6,
                        None,
                        None,
                        "Sites",
                    ),
                ],
            )

        imported = import_excel.ensure_site_area_data_loaded(workbook_path)

        self.assertEqual(imported, 2)
        new_site = database.get_site("CTG1180")
        self.assertEqual(new_site["site_name"], "New site")
        self.assertEqual(new_site["thana"], "Panchlaish")
        edited_site = database.get_site("CTG0715")
        self.assertEqual(edited_site["site_name"], "Admin-edited name")
        self.assertEqual(edited_site["address"], "Admin-edited address")
        self.assertEqual(edited_site["district"], "Chattogram")
        self.assertEqual(edited_site["thana"], "Panchlaish")

    def test_startup_key_import_loads_formatted_site_codes(self) -> None:
        workbook_path = Path(self.temp_dir.name) / "keys.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Chittagong"
        sheet.append(["Site Code", "Key Profile", "Keys Location on the Board"])
        sheet.append(["CTG_X0715", "Abloy_212+Roof Local", 2.11])
        workbook.save(workbook_path)

        imported = import_excel.ensure_site_keys_data_loaded(workbook_path)

        self.assertEqual(imported, 1)
        keys = database.get_site_keys("CTG0715")
        self.assertEqual(len(keys), 1)
        self.assertEqual(keys[0]["site_code"], "CTG_X0715")
        self.assertEqual(keys[0]["key_details"], "Abloy_212+Roof Local")
        self.assertEqual(keys[0]["board_location"], "2.11")

    def test_manual_and_whatsapp_attendance_are_deduplicated_per_employee_day(self) -> None:
        database.add_employee("EMP001", "Test Employee")
        database.add_employee("EMP002", "Absent Employee")
        self.assertTrue(database.record_attendance("EMP001", "manual"))
        self.assertFalse(database.record_attendance("EMP001", "whatsapp"))
        present, absent = database.get_today_attendance()
        self.assertEqual([row["employee_id"] for row in present], ["EMP001"])
        self.assertEqual([row["employee_id"] for row in absent], ["EMP002"])

    def test_whatsapp_attendance_worker_matches_active_employee_and_deduplicates(self) -> None:
        database.add_employee("EMP001", "Test Employee")
        payload = {
            "text": "Attendance: Test Employee EMP001 present",
            "received_at": datetime.now(timezone.utc).isoformat(),
        }
        output = StringIO()
        with patch("sys.stdin", StringIO(json.dumps(payload))), redirect_stdout(output):
            self.assertEqual(attendance_worker.main(), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "saved")
        self.assertEqual(result["employees"], ["Test Employee"])

        output = StringIO()
        with patch("sys.stdin", StringIO(json.dumps(payload))), redirect_stdout(output):
            self.assertEqual(attendance_worker.main(), 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "duplicate")

    def test_whatsapp_group_employee_sync_saves_phone_name_photo_and_stable_id(self) -> None:
        database.add_employee("EMP001", "Existing Employee")
        database.update_employee_profile(
            "EMP001",
            "Address",
            "Technician",
            "+880 1712-345678",
        )
        payload = {
            "employees": [
                {
                    "whatsapp_id": "8801712345678@s.whatsapp.net",
                    "name": "Synced Employee",
                    "mobile": "8801712345678",
                    "photo_base64": "cGhvdG8=",
                }
            ]
        }
        output = StringIO()
        with patch("sys.stdin", StringIO(json.dumps(payload))), redirect_stdout(output):
            self.assertEqual(employee_sync_worker.main(), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["employee_ids"], ["EMP001"])

        employee = database.get_employee("EMP001")
        self.assertEqual(employee["full_name"], "Synced Employee")
        self.assertEqual(employee["mobile"], "8801712345678")
        self.assertEqual(employee["photo"], b"photo")
        self.assertEqual(employee["whatsapp_id"], "8801712345678@s.whatsapp.net")
        self.assertEqual(len(database.get_live_employees()), 1)

    def test_whatsapp_group_employee_sync_uses_phone_as_employee_id(self) -> None:
        employee_id = database.upsert_whatsapp_employee(
            "8801712345678@s.whatsapp.net",
            "Synced Employee",
            "8801712345678",
            b"profile",
        )
        self.assertEqual(employee_id, "8801712345678")
        employee = database.get_employee(employee_id)
        self.assertEqual(employee["full_name"], "Synced Employee")
        self.assertEqual(employee["mobile"], "8801712345678")
        self.assertEqual(employee["photo"], b"profile")

    def test_menus_always_have_back_and_home_controls(self) -> None:
        for menu in (
            home_keyboard(),
            master_admin_keyboard(),
            attendance_keyboard(),
            tt_keyboard(),
        ):
            self.assertEqual(
                [button.text for button in menu.keyboard[-1]],
                ["⬅️ Back", "🏠 Home"],
            )
        prompt = BotMessageMiddleware._with_navigation(None)
        self.assertEqual(
            [button.text for button in prompt.keyboard[-1]],
            ["⬅️ Back", "🏠 Home"],
        )
        employee_markup = employee_list_keyboard([("EMP001", "Test Employee", "🟢")])
        tt_markup = tt_list_keyboard([(1, "CTG715", "PG Running", "", None)])
        for markup in (employee_markup, tt_markup):
            self.assertEqual(
                [button.text for button in markup.inline_keyboard[-1]],
                ["⬅️ Back", "🏠 Home"],
            )

    def test_tt_assignment_populates_movement_and_employee_profile(self) -> None:
        database.add_employee("EMP001", "Test Employee")
        self.assertTrue(
            database.update_employee_profile(
                "EMP001",
                "Test address",
                "Technician",
                "+8801000000000",
            )
        )
        self.assertTrue(database.set_employee_photo("EMP001", b"test-image"))
        records = parse_tt_message(
            "PGR team for CTG0001",
            source_chat_id="group-jid",
            source_message_id="message-1",
            source_sender_id="sender-jid",
            sender_name="Test Sender",
            source_group_name="Test Group",
            received_at=datetime.now(timezone.utc).isoformat(),
        )
        self.assertEqual(database.ingest_tt_records(records), records)
        ticket = database.get_active_tts()[0]
        self.assertTrue(database.assign_tt(ticket["tt_id"], "EMP001", 25))
        self.assertEqual(database.get_active_tts()[0]["full_name"], "Test Employee")

        movement = database.get_live_employees()[0]
        self.assertEqual(movement["destination_site_code"], "CTG0001")
        self.assertEqual(movement["eta_minutes"], 25)
        profile = database.get_employee("EMP001")
        self.assertEqual(profile["home_address"], "Test address")
        self.assertEqual(profile["designation"], "Technician")
        self.assertEqual(profile["photo"], b"test-image")
        self.assertTrue(database.remove_employee("EMP001"))
        ticket = database.get_active_tts()[0]
        self.assertIsNone(ticket["assigned_employee_id"])
        self.assertEqual(ticket["status"], "open")

    def test_both_whatsapp_samples_extract_three_pg_running_sites(self) -> None:
        expected = [
            ["CTG0755", "CTG0080", "CTG0329"],
            ["CTG0076", "CTG1157", "CTG0185"],
        ]
        for sample, site_codes in zip((TT_SAMPLE_ONE, TT_SAMPLE_TWO), expected):
            with self.subTest(site_codes=site_codes):
                records = self.parse_sample(sample)
                self.assertEqual([record.site_code for record in records], site_codes)
                self.assertEqual({record.work_type for record in records}, {"PG Running"})
                self.assertTrue(
                    all(record.sender_name == "MD SOHEL RANA" for record in records)
                )
                self.assertTrue(
                    all(
                        record.source_group_name == "PGR Operations"
                        for record in records
                    )
                )
                self.assertTrue(
                    all(
                        record.received_at == "2025-06-30T12:30:00+00:00"
                        for record in records
                    )
                )

    def test_parser_ignores_non_pgr_or_messages_without_sites(self) -> None:
        self.assertEqual(self.parse_sample("Alarm report for CTG0755"), [])
        self.assertEqual(self.parse_sample("PGR team is on the way"), [])

    def test_parser_deduplicates_codes_and_database_deduplicates_message_sites(self) -> None:
        records = self.parse_sample("PGR CTG0755 CTG0080 CTG0755")
        self.assertEqual([record.site_code for record in records], ["CTG0755", "CTG0080"])
        inserted = database.ingest_tt_records(records)
        self.assertEqual([record.site_code for record in inserted], ["CTG0755", "CTG0080"])
        self.assertEqual(database.ingest_tt_records(records), [])
        with database.connect() as connection:
            rows = connection.execute(
                """
                SELECT site_code, source_sender_id, sender_name,
                       source_group_name, received_at
                FROM tt_records
                ORDER BY site_code
                """
            ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["source_sender_id"], "sender-jid")
        self.assertEqual(rows[0]["sender_name"], "MD SOHEL RANA")
        self.assertEqual(rows[0]["source_group_name"], "PGR Operations")
        self.assertEqual(rows[0]["received_at"], "2025-06-30T12:30:00+00:00")

    def test_tt_notification_contains_sites_and_source_metadata(self) -> None:
        records = self.parse_sample(TT_SAMPLE_ONE)
        notification = format_tt_notification(records)
        self.assertIn("CTG0755, CTG0080, CTG0329", notification)
        self.assertIn("PG Running", notification)
        self.assertIn("MD SOHEL RANA", notification)
        self.assertIn("PGR Operations", notification)

    def test_worker_parses_and_saves_without_live_telegram_send(self) -> None:
        payload = {
            "text": "এই সাইটে টিম পাঠান CTG0101 and CTG0102",
            "source_chat_id": "group-jid",
            "source_message_id": "worker-message",
            "source_sender_id": "sender-jid",
            "sender_name": "Worker Test",
            "source_group_name": "Operations",
            "received_at": "2025-06-30T12:30:00+00:00",
            "source_group_role": "group",
            "chat_type": "direct",
        }
        output = StringIO()
        with (
            patch("sys.stdin", StringIO(json.dumps(payload))),
            patch("app.tt_worker.extract_message", return_value=({}, None)),
            redirect_stdout(output),
        ):
            exit_code = asyncio.run(tt_worker.main())

        self.assertEqual(exit_code, 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "saved_without_admin_recipient")
        self.assertEqual(result["site_codes"], ["CTG0101", "CTG0102"])
        self.assertEqual(len(database.get_active_tts()), 2)
        tickets, messages = database.get_tt_site_history("CTG0101", "2025-06-30")
        self.assertEqual(len(tickets), 1)
        self.assertEqual(len(messages), 1)

    def test_recharge_group_message_creates_employee_attributed_recharge_tt(self) -> None:
        employee_id = database.upsert_whatsapp_employee(
            "employee-jid",
            "Rafi Ahmed",
            "8801712345678",
        )
        payload = {
            "text": "Recharge completed for CTG0715",
            "source_chat_id": "recharge-group",
            "source_message_id": "recharge-message",
            "source_sender_id": "employee-jid",
            "source_sender_phone": "8801712345678",
            "sender_name": "WhatsApp Display",
            "source_group_name": "EM_Token_poin",
            "source_group_role": "recharge",
            "chat_type": "group",
            "received_at": "2025-06-30T12:30:00+00:00",
        }
        output = StringIO()
        with (
            patch("sys.stdin", StringIO(json.dumps(payload))),
            patch("app.tt_worker.extract_message", return_value=({}, None)),
            patch("app.tt_worker.generate_tt_tracker"),
            redirect_stdout(output),
        ):
            self.assertEqual(asyncio.run(tt_worker.main()), 0)

        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "saved_without_admin_recipient")
        tickets, messages = database.get_tt_site_history("CTG715", "2025-06-30")
        self.assertEqual(len(tickets), 1)
        self.assertEqual(tickets[0]["work_type"], "Recharge")
        self.assertEqual(tickets[0]["sender_name"], "Rafi Ahmed")
        self.assertEqual(tickets[0]["assigned_employee_id"], employee_id)
        self.assertEqual(tickets[0]["activity_employee_name"], "Rafi Ahmed")
        self.assertEqual(messages[0]["source_group_role"], "recharge")

    def test_sending_event_matches_oldest_bl_tt_once_and_keeps_aggregate_signals(self) -> None:
        records = parse_tt_message(
            "Trouble Ticket CTG0715",
            source_chat_id="bl-group",
            source_message_id="tt-message",
            source_sender_id="sender",
            sender_name="BL Sender",
            source_group_name="BL",
            received_at="2025-06-30T01:00:00+00:00",
            source_group_role="bl",
        )
        database.ingest_tt_records(records)
        self.assertEqual(
            database.mark_tt_sending(
                "bl-group",
                "sending-with-code",
                ["CTG715"],
                "2025-06-30T01:12:00+00:00",
            ),
            (True, 1),
        )
        self.assertEqual(
            database.mark_tt_sending(
                "bl-group",
                "sending-with-code",
                ["CTG715"],
                "2025-06-30T01:12:00+00:00",
            ),
            (False, 0),
        )
        self.assertEqual(
            database.mark_tt_sending(
                "bl-group",
                "aggregate-sending",
                [],
                "2025-06-30T01:13:00+00:00",
            ),
            (True, 0),
        )
        summary = database.get_tt_tracking_summary(
            "2025-06-30",
            start_time="07:00:00",
            end_time="17:00:01",
        )
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["sending"], 2)
        self.assertEqual(summary["matched_sending"], 1)
        self.assertEqual(summary["records"][0]["sending_minutes"], 12)

    def test_tracking_worker_processes_sending_events_idempotently(self) -> None:
        records = parse_tt_message(
            "TT CTG0715",
            source_chat_id="bl-group",
            source_message_id="tt-message",
            source_sender_id="sender",
            sender_name="BL Sender",
            source_group_name="BL",
            received_at="2025-06-30T01:00:00+00:00",
            source_group_role="bl",
        )
        database.ingest_tt_records(records)
        payload = {
            "event_type": "sending",
            "text": "Sending CTG0715",
            "source_chat_id": "bl-group",
            "source_message_id": "sending-message",
            "source_sender_id": "sender",
            "sender_name": "BL Sender",
            "source_group_name": "BL",
            "received_at": "2025-06-30T01:15:00+00:00",
        }
        output = StringIO()
        with (
            patch("sys.stdin", StringIO(json.dumps(payload))),
            patch("app.tt_tracking_worker.generate_tt_tracker"),
            redirect_stdout(output),
        ):
            self.assertEqual(tt_tracking_worker.main(), 0)
        self.assertEqual(json.loads(output.getvalue())["matched"], 1)

        output = StringIO()
        with (
            patch("sys.stdin", StringIO(json.dumps(payload))),
            patch("app.tt_tracking_worker.generate_tt_tracker"),
            redirect_stdout(output),
        ):
            self.assertEqual(tt_tracking_worker.main(), 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "duplicate")

    def test_metro_completion_matches_only_metro_tts_and_records_duration(self) -> None:
        for role, message_id in (("bl", "bl-ticket"), ("metro", "metro-ticket")):
            records = parse_tt_message(
                f"TT {'CTG716' if role == 'bl' else 'CTG715'}",
                source_chat_id=f"{role}-group",
                source_message_id=message_id,
                source_sender_id="sender",
                sender_name="Sender",
                source_group_name=role,
                received_at="2025-06-30T01:00:00+00:00",
                source_group_role=role,
            )
            database.ingest_tt_records(records)
        self.assertEqual(
            database.mark_metro_tt_completed(
                "daily-group",
                "done-message",
                ["CTG715"],
                "2025-06-30T01:45:00+00:00",
                "Employee One",
            ),
            (True, 1),
        )
        self.assertEqual(
            database.mark_metro_tt_completed(
                "daily-group",
                "done-message",
                ["CTG715"],
                "2025-06-30T01:45:00+00:00",
                "Employee One",
            ),
            (False, 0),
        )
        with database.connect() as connection:
            rows = connection.execute(
                """
                SELECT source_group_role, status, completion_minutes,
                       completion_sender
                FROM tt_records ORDER BY source_group_role
                """
            ).fetchall()
        metro = next(row for row in rows if row["source_group_role"] == "metro")
        bl = next(row for row in rows if row["source_group_role"] == "bl")
        self.assertEqual(metro["status"], "completed")
        self.assertEqual(metro["completion_minutes"], 45)
        self.assertEqual(metro["completion_sender"], "Employee One")
        self.assertIsNone(bl["completion_minutes"])

    def test_area_summary_and_0700_to_1700_excel_export(self) -> None:
        with database.connect() as connection:
            connection.executemany(
                """
                INSERT INTO sites (site_code, site_name, district, thana, source_sheet)
                VALUES (?, ?, ?, ?, 'test')
                """,
                (
                    ("CTG715", "Hathazari Site", "Chattogram", "Hathazari"),
                    ("CTG716", "Patiya Site", "Chattogram", "Patiya"),
                ),
            )
        for code, message_id, timestamp in (
            ("CTG715", "in-window", "2025-06-30T01:00:00+00:00"),
            ("CTG716", "out-of-window", "2025-06-30T11:01:00+00:00"),
        ):
            records = parse_tt_message(
                f"TT {code}",
                source_chat_id="bl-group",
                source_message_id=message_id,
                source_sender_id="sender",
                sender_name="Sender",
                source_group_name="BL",
                received_at=timestamp,
                source_group_role="bl",
            )
            database.ingest_tt_records(records)
        metro_records = parse_tt_message(
            "TT CTG717",
            source_chat_id="metro-group",
            source_message_id="metro-in-window",
            source_sender_id="sender",
            sender_name="Sender",
            source_group_name="Metro",
            received_at="2025-06-30T02:00:00+00:00",
            source_group_role="metro",
        )
        database.ingest_tt_records(metro_records)
        with database.connect() as connection:
            connection.execute(
                """
                INSERT INTO tt_records (
                    source_chat_id, source_message_id, source_sender_id,
                    sender_name, source_group_name, site_code, work_type,
                    received_at, source_group_role, issue,
                    activity_employee_name
                ) VALUES (
                    'recharge-group', 'recharge-message', 'employee-jid',
                    'Rafi Ahmed', 'EM_Token_poin', 'CTG718', 'Recharge',
                    '2025-06-30T03:00:00+00:00', 'recharge',
                    'Recharge completed', 'Rafi Ahmed'
                )
                """
            )

        from openpyxl import Workbook, load_workbook
        from app import tt_reporting

        template = Path(self.temp_dir.name) / "template.xlsx"
        workbook = Workbook()
        workbook.active.title = "BL Traker"
        workbook["BL Traker"].append(
            ("Date", "Site ID", "BL Responsible", "Notification time", "TT Type", "Issue", "Remarks")
        )
        for sheet_name, headers in (
            ("KTBL Traker", ("Date", "Site ID", "Name", "Notification time", "Attend Time", "TT Type", "Issue", "Attend Person", "Remarks")),
            ("STL Traker", ("Date", "Site ID", "Name", "Notification time", "TT Type", "Issue", "Remarks")),
        ):
            sheet = workbook.create_sheet(sheet_name)
            sheet.append(headers)
        workbook.save(template)

        with (
            patch.object(tt_reporting, "TRACKER_TEMPLATE", template),
            patch.object(
                tt_reporting, "_report_directory", return_value=Path(self.temp_dir.name)
            ),
        ):
            generated = generate_tt_export(date(2025, 6, 30))
        self.assertTrue(generated.is_file())
        report = load_workbook(generated, data_only=True)
        self.assertEqual(report["BL Traker"].max_column, 7)
        self.assertEqual(report["KTBL Traker"].max_column, 9)
        self.assertEqual(report["STL Traker"].max_column, 7)
        self.assertEqual(report.sheetnames[0], "TT Tracker")
        daily_tracker = report["TT Tracker"]
        self.assertEqual(daily_tracker["A1"].value.date(), date(2025, 6, 30))
        self.assertEqual(daily_tracker["A2"].value.date(), date(2025, 6, 30))
        self.assertEqual(daily_tracker["B2"].value, "CTG715")
        self.assertEqual(daily_tracker["C2"].value, "Sender")
        self.assertEqual(daily_tracker["E2"].value, "TT")
        self.assertEqual(daily_tracker["F2"].value, "TT CTG715")
        self.assertEqual(str(next(iter(daily_tracker.merged_cells.ranges))), "A1:F1")
        self.assertEqual(report["BL Traker"]["B2"].value, "CTG715")
        self.assertEqual(report["BL Traker"]["B3"].value, "CTG718")
        self.assertEqual(report["BL Traker"]["C3"].value, "Rafi Ahmed")
        self.assertEqual(report["BL Traker"]["E3"].value, "Recharge")
        self.assertIn("Recharge by Rafi Ahmed", report["BL Traker"]["G3"].value)
        self.assertEqual(report["KTBL Traker"]["B2"].value, "CTG717")
        self.assertEqual(report["STL Traker"]["B2"].value, "CTG717")
        self.assertIsNone(report["STL Traker"]["H2"].value)
        self.assertEqual(
            report.sheetnames,
            ["TT Tracker", "BL Traker", "KTBL Traker", "STL Traker"],
        )
        self.assertEqual(
            tuple(cell.value for cell in report["BL Traker"][1]),
            ("Date", "Site ID", "BL Responsible", "Notification time", "TT Type", "Issue", "Remarks"),
        )
        self.assertEqual(report["BL Traker"]["G2"].value, "Pending Sending")
        report.close()

    def test_tt_deduplicates_by_normalized_site_and_received_minute(self) -> None:
        first = parse_tt_message(
            "TT CTG0715",
            source_chat_id="group-one",
            source_message_id="message-one",
            source_sender_id="sender-one",
            sender_name="Sender One",
            source_group_name="Group One",
            received_at="2025-06-30T01:00:05+00:00",
            source_group_role="bl",
        )
        second = parse_tt_message(
            "Team to CTG715",
            source_chat_id="direct-chat",
            source_message_id="message-two",
            source_sender_id="sender-two",
            sender_name="Sender Two",
            source_group_name="Direct",
            received_at="2025-06-30T01:00:59+00:00",
            source_group_role="group",
            force_tt=True,
        )
        self.assertEqual(len(database.ingest_tt_records(first)), 1)
        self.assertEqual(database.ingest_tt_records(second), [])
        recharge = replace(
            first[0],
            source_chat_id="recharge-group",
            source_message_id="recharge-message",
            source_group_role="recharge",
            work_type="Recharge",
        )
        self.assertEqual(database.ingest_tt_records([recharge]), [recharge])
        duplicate_recharge = replace(
            recharge,
            source_chat_id="another-recharge-group",
            source_message_id="another-recharge-message",
        )
        self.assertEqual(database.ingest_tt_records([duplicate_recharge]), [])
        with database.connect() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM tt_records").fetchone()[0],
                2,
            )

    def test_manual_tt_and_site_history_join_group_activity(self) -> None:
        database.add_employee("EMP001", "Rafi Ahmed")
        self.assertTrue(
            database.create_manual_tt(
                site_code="CTG_X0715",
                received_at="2025-06-30T14:35:00+06:00",
                caller="Customer",
                issue="Power down",
                created_by="123",
            )
        )
        self.assertFalse(
            database.create_manual_tt(
                site_code="CTG715",
                received_at="2025-06-30T14:35:59+06:00",
                caller="Customer",
                issue="Power down",
                created_by="456",
            )
        )
        database.save_whatsapp_message(
            source_chat_id="daily-group",
            source_message_id="activity-1",
            chat_type="group",
            source_group_role="daily",
            source_group_name="Daily Activity",
            source_sender_id="employee-jid",
            sender_name="Rafi Ahmed",
            received_at="2025-06-30T09:00:00+00:00",
            message_text="Rafi at CTG715 15:00 work completed",
            site_codes=["CTG715"],
            extracted={"employee": "Rafi Ahmed", "completed": True},
            extraction_provider=None,
            is_relevant=True,
        )
        self.assertEqual(
            database.update_tt_from_activity(
                "CTG0715",
                "2025-06-30T09:00:00+00:00",
                arrival_at="2025-06-30T09:00:00+00:00",
                activity="work completed",
                activity_employee_name="Rafi Ahmed",
            ),
            1,
        )
        self.assertEqual(
            database.mark_metro_tt_completed(
                "daily-group",
                "activity-1",
                ["CTG715"],
                "2025-06-30T09:00:00+00:00",
                "Rafi Ahmed",
            ),
            (True, 1),
        )
        tickets, messages = database.get_tt_site_history("CTG715", "2025-06-30")
        self.assertEqual(len(tickets), 1)
        self.assertEqual(tickets[0]["activity_employee_name"], "Rafi Ahmed")
        self.assertEqual(tickets[0]["employee_name"], "Rafi Ahmed")
        self.assertEqual(tickets[0]["status"], "completed")
        self.assertEqual(tickets[0]["completion_minutes"], 25)
        self.assertEqual(len(messages), 1)
        self.assertIn("work completed", messages[0]["message_text"])

    def test_ai_extraction_falls_back_and_rejects_unsupported_claims(self) -> None:
        message = "PGA CTG715 power alarm at 14:30"
        provider_result = {
            "tt_type": "PGA",
            "issue": "power alarm",
            "activity": "completed",
            "employee": "Unknown Employee",
            "arrival_time": "14:30",
            "completed": True,
            "evidence": {
                "tt_type": "PGA",
                "issue": "power alarm",
                "activity": "completed",
                "employee": "Unknown Employee",
                "arrival_time": "at 14:30",
                "completed": "completed",
            },
        }
        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "",
                    "GEMINI-api": "test-gemini",
                    "OPENROUTER_API_KEY": "test-openrouter",
                },
            ),
            patch.object(
                tt_extractor,
                "_request_gemini",
                side_effect=OSError("provider unavailable"),
            ),
            patch.object(
                tt_extractor,
                "_request_openrouter",
                return_value=provider_result,
            ),
        ):
            extracted, provider = tt_extractor.extract_message(message, ["CTG715"])
        self.assertEqual(provider, "OpenRouter")
        self.assertEqual(extracted["tt_type"], "PGA")
        self.assertEqual(extracted["issue"], "power alarm")
        self.assertEqual(extracted["arrival_time"], "14:30")
        self.assertEqual(extracted["employee"], "")
        self.assertEqual(extracted["activity"], "")
        self.assertFalse(extracted["completed"])
        self.assertEqual(
            tt_worker._arrival_timestamp("14:30", "2025-06-30T09:00:00+00:00"),
            "2025-06-30T14:30:00+06:00",
        )
        self.assertFalse(tt_extractor.is_explicit_completion("Work is not done", True))
        self.assertTrue(tt_extractor.is_explicit_completion("Work completed"))

    def test_legacy_gemini_key_is_read_from_env_file_without_dotenv_parsing(self) -> None:
        legacy_env = Path(self.temp_dir.name) / "legacy.env"
        legacy_env.write_text("GEMINI-api=fixture-key\n", encoding="utf-8")
        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "",
                    "GEMINI-api": "",
                    "OPENROUTER_API_KEY": "",
                },
            ),
            patch.object(tt_extractor, "ENV_FILE", legacy_env),
            patch.object(tt_extractor, "_request_gemini", return_value={}) as request,
        ):
            extracted, provider = tt_extractor.extract_message("PGA CTG715", ["CTG715"])
        self.assertEqual(provider, "Gemini")
        self.assertEqual(extracted["issue"], "")
        self.assertEqual(request.call_args.args[2], "fixture-key")

    def test_legacy_message_unique_constraint_migrates_without_losing_tt(self) -> None:
        legacy_path = Path(self.temp_dir.name) / "legacy.sqlite3"
        with sqlite3.connect(legacy_path) as connection:
            connection.execute(
                """
                CREATE TABLE tt_records (
                    tt_id INTEGER PRIMARY KEY,
                    source_chat_id TEXT NOT NULL,
                    source_message_id TEXT NOT NULL,
                    site_code TEXT NOT NULL COLLATE NOCASE,
                    work_type TEXT NOT NULL,
                    scheduled_time TEXT,
                    received_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    assigned_employee_id TEXT,
                    eta_minutes INTEGER,
                    UNIQUE(source_chat_id, source_message_id)
                )
                """
            )
            connection.execute(
                """
                INSERT INTO tt_records (
                    source_chat_id, source_message_id, site_code, work_type,
                    received_at
                ) VALUES ('group-jid', 'legacy-message', 'CTG0001',
                          'PG Running', '2025-06-30T12:30:00+00:00')
                """
            )

        with patch.dict(os.environ, {"DATABASE_PATH": str(legacy_path)}):
            database.initialize_database()
            new_records = parse_tt_message(
                "PGR CTG0002",
                source_chat_id="group-jid",
                source_message_id="legacy-message",
                source_sender_id="sender-jid",
                sender_name="Sender",
                source_group_name="Group",
                received_at="2025-06-30T12:31:00+00:00",
            )
            self.assertEqual(database.ingest_tt_records(new_records), new_records)
            with database.connect() as connection:
                rows = connection.execute(
                    "SELECT site_code, source_group_role, sending_at, completed_at "
                    "FROM tt_records ORDER BY site_code"
                ).fetchall()
            self.assertEqual([row["site_code"] for row in rows], ["CTG0001", "CTG0002"])
            self.assertEqual(rows[0]["source_group_role"], "legacy")
            self.assertIsNone(rows[0]["sending_at"])
            self.assertIsNone(rows[0]["completed_at"])

    def test_password_change_persists_with_private_file_permissions(self) -> None:
        env_path = Path(self.temp_dir.name) / ".env"
        settings = Settings(
            bot_token="test-token",
            admin_password="old-admin",
            employee_password="old-employee",
            master_admin_password="old-master",
            database_path="data/test.sqlite3",
        )
        with patch.object(config, "ENV_FILE", env_path):
            config.update_password(settings, "ADMIN_PASSWORD", "new-test-password")

        self.assertEqual(settings.admin_password, "new-test-password")
        self.assertEqual(env_path.stat().st_mode & 0o777, 0o600)
        self.assertIn("ADMIN_PASSWORD", env_path.read_text())


if __name__ == "__main__":
    unittest.main()
