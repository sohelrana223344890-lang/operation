import os
import re
import sqlite3
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

from dotenv import load_dotenv
from app.tt_parser import ParsedTT

BANGLADESH_TIMEZONE = timezone(timedelta(hours=6))

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def connect() -> sqlite3.Connection:
    """SQLite ডাটাবেসে সংযোগ তৈরি করুন।"""
    configured_path = os.getenv("DATABASE_PATH", "").strip() or "data/operation.db"
    database_path = Path(configured_path)
    if not database_path.is_absolute():
        database_path = Path(__file__).resolve().parent.parent / database_path
    database_path.parent.mkdir(parents=True, exist_ok=True)
    if database_path.parent == Path(__file__).resolve().parent.parent / "data":
        database_path.parent.chmod(0o700)
    connection = sqlite3.connect(database_path)
    database_path.chmod(0o600)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database() -> None:
    """সাইট ও চাবির জন্য প্রয়োজনীয় টেবিল তৈরি করুন।"""
    with connect() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS sites (
                site_code TEXT PRIMARY KEY COLLATE NOCASE,
                site_name TEXT,
                address TEXT,
                latitude REAL,
                longitude REAL,
                office TEXT,
                district TEXT,
                thana TEXT,
                source_sheet TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS site_keys (
                id INTEGER PRIMARY KEY,
                site_code TEXT NOT NULL COLLATE NOCASE,
                key_details TEXT NOT NULL,
                board_location TEXT,
                source_sheet TEXT NOT NULL,
                UNIQUE(site_code, key_details, source_sheet)
            );

            CREATE INDEX IF NOT EXISTS idx_site_keys_code
                ON site_keys(site_code);

            CREATE TABLE IF NOT EXISTS employees (
                employee_id TEXT PRIMARY KEY COLLATE NOCASE,
                full_name TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                is_on_duty INTEGER NOT NULL DEFAULT 0,
                latitude REAL,
                longitude REAL,
                battery_percent INTEGER,
                network_type TEXT,
                data_on INTEGER,
                gps_on INTEGER,
                site_code TEXT,
                work_type TEXT,
                updated_at TEXT,
                photo BLOB,
                home_address TEXT,
                designation TEXT,
                mobile TEXT,
                whatsapp_id TEXT
            );

            CREATE TABLE IF NOT EXISTS tasks (
                task_id INTEGER PRIMARY KEY,
                employee_id TEXT,
                task_type TEXT,
                description TEXT,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );

            CREATE INDEX IF NOT EXISTS idx_tasks_created_at
                ON tasks(created_at);

            CREATE TABLE IF NOT EXISTS settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_preferences (
                telegram_user_id INTEGER PRIMARY KEY,
                language TEXT NOT NULL DEFAULT 'en',
                updated_at TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                )
            );

            CREATE TABLE IF NOT EXISTS sessions (
                user_id INTEGER PRIMARY KEY,
                employee_id TEXT,
                roles TEXT
            );

            CREATE TABLE IF NOT EXISTS employee_chat_history (
                history_id INTEGER PRIMARY KEY,
                employee_id TEXT NOT NULL COLLATE NOCASE,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                direction TEXT NOT NULL CHECK (direction IN ('input', 'output')),
                content TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                )
            );

            CREATE INDEX IF NOT EXISTS idx_employee_chat_history_owner
                ON employee_chat_history(employee_id, history_id);

            CREATE INDEX IF NOT EXISTS idx_employee_chat_history_chat
                ON employee_chat_history(employee_id, chat_id, message_id);

            CREATE TABLE IF NOT EXISTS admin_notification_chats (
                telegram_user_id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL UNIQUE,
                registered_at TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                )
            );

            CREATE TABLE IF NOT EXISTS attendance (
                attendance_id INTEGER PRIMARY KEY,
                employee_id TEXT NOT NULL COLLATE NOCASE,
                attendance_date TEXT NOT NULL,
                marked_at TEXT NOT NULL,
                source TEXT NOT NULL,
                UNIQUE(employee_id, attendance_date)
            );

            CREATE TABLE IF NOT EXISTS tt_records (
                tt_id INTEGER PRIMARY KEY,
                source_chat_id TEXT NOT NULL,
                source_message_id TEXT NOT NULL,
                source_sender_id TEXT NOT NULL DEFAULT '',
                sender_name TEXT NOT NULL DEFAULT '',
                source_group_name TEXT NOT NULL DEFAULT '',
                site_code TEXT NOT NULL COLLATE NOCASE,
                work_type TEXT NOT NULL,
                scheduled_time TEXT,
                received_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                assigned_employee_id TEXT,
                eta_minutes INTEGER,
                source_group_role TEXT NOT NULL DEFAULT 'legacy',
                issue TEXT NOT NULL DEFAULT '',
                sending_at TEXT,
                sending_minutes INTEGER,
                received_by TEXT,
                arrival_at TEXT,
                activity TEXT,
                activity_employee_name TEXT,
                completed_at TEXT,
                completion_minutes INTEGER,
                completion_sender TEXT,
                dedupe_key TEXT,
                UNIQUE(source_chat_id, source_message_id, site_code)
            );

            CREATE INDEX IF NOT EXISTS idx_tt_status_received
                ON tt_records(status, received_at);

            CREATE TABLE IF NOT EXISTS tt_sending_events (
                event_id INTEGER PRIMARY KEY,
                source_chat_id TEXT NOT NULL,
                source_message_id TEXT NOT NULL,
                site_codes TEXT NOT NULL,
                received_at TEXT NOT NULL,
                matched_count INTEGER NOT NULL DEFAULT 0,
                UNIQUE(source_chat_id, source_message_id)
            );

            CREATE TABLE IF NOT EXISTS whatsapp_messages (
                source_chat_id TEXT NOT NULL,
                source_message_id TEXT NOT NULL,
                chat_type TEXT NOT NULL,
                source_group_role TEXT NOT NULL,
                source_group_name TEXT NOT NULL DEFAULT '',
                source_sender_id TEXT NOT NULL DEFAULT '',
                sender_name TEXT NOT NULL DEFAULT '',
                received_at TEXT NOT NULL,
                message_text TEXT NOT NULL,
                site_codes_json TEXT NOT NULL DEFAULT '[]',
                extracted_json TEXT NOT NULL DEFAULT '{}',
                extraction_provider TEXT,
                is_relevant INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(source_chat_id, source_message_id)
            );

            CREATE INDEX IF NOT EXISTS idx_whatsapp_messages_received
                ON whatsapp_messages(received_at, source_group_role);

            CREATE TABLE IF NOT EXISTS whatsapp_message_sites (
                source_chat_id TEXT NOT NULL,
                source_message_id TEXT NOT NULL,
                site_code TEXT NOT NULL,
                site_code_key TEXT NOT NULL,
                PRIMARY KEY(source_chat_id, source_message_id, site_code_key)
            );

            CREATE INDEX IF NOT EXISTS idx_whatsapp_message_sites_code_time
                ON whatsapp_message_sites(site_code_key, source_chat_id, source_message_id);

            CREATE TABLE IF NOT EXISTS tt_completion_events (
                event_id INTEGER PRIMARY KEY,
                source_chat_id TEXT NOT NULL,
                source_message_id TEXT NOT NULL,
                site_codes TEXT NOT NULL,
                completed_at TEXT NOT NULL,
                matched_count INTEGER NOT NULL DEFAULT 0,
                UNIQUE(source_chat_id, source_message_id)
            );
            """
        )
        site_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(sites)")
        }
        for column in ("district", "thana"):
            if column not in site_columns:
                connection.execute(f"ALTER TABLE sites ADD COLUMN {column} TEXT")

        employee_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(employees)")
        }
        for column, column_type in (
            ("photo", "BLOB"),
            ("home_address", "TEXT"),
            ("designation", "TEXT"),
            ("mobile", "TEXT"),
            ("whatsapp_id", "TEXT"),
        ):
            if column not in employee_columns:
                connection.execute(f"ALTER TABLE employees ADD COLUMN {column} {column_type}")

        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_employees_whatsapp_id
            ON employees(whatsapp_id COLLATE NOCASE)
            WHERE whatsapp_id IS NOT NULL
            """
        )

        legacy_message_index = False
        for index in connection.execute("PRAGMA index_list(tt_records)"):
            if not index["unique"]:
                continue
            indexed_columns = [
                row["name"]
                for row in connection.execute(
                    f"PRAGMA index_info({index['name']})"
                )
            ]
            if indexed_columns == ["source_chat_id", "source_message_id"]:
                legacy_message_index = True
                break

        if legacy_message_index:
            connection.execute("DROP TABLE IF EXISTS tt_records_v2")
            connection.execute(
                """
                CREATE TABLE tt_records_v2 (
                    tt_id INTEGER PRIMARY KEY,
                    source_chat_id TEXT NOT NULL,
                    source_message_id TEXT NOT NULL,
                    source_sender_id TEXT NOT NULL DEFAULT '',
                    sender_name TEXT NOT NULL DEFAULT '',
                    source_group_name TEXT NOT NULL DEFAULT '',
                    site_code TEXT NOT NULL COLLATE NOCASE,
                    work_type TEXT NOT NULL,
                    scheduled_time TEXT,
                    received_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    assigned_employee_id TEXT,
                    eta_minutes INTEGER,
                    source_group_role TEXT NOT NULL DEFAULT 'legacy',
                    issue TEXT NOT NULL DEFAULT '',
                    sending_at TEXT,
                    sending_minutes INTEGER,
                    received_by TEXT,
                    arrival_at TEXT,
                    activity TEXT,
                    activity_employee_name TEXT,
                    completed_at TEXT,
                    completion_minutes INTEGER,
                    completion_sender TEXT,
                    dedupe_key TEXT,
                    UNIQUE(source_chat_id, source_message_id, site_code)
                )
                """
            )
            connection.execute(
                """
                INSERT INTO tt_records_v2 (
                    tt_id, source_chat_id, source_message_id, source_sender_id,
                    sender_name, source_group_name, site_code, work_type,
                    scheduled_time, received_at, status, assigned_employee_id,
                    eta_minutes, source_group_role, issue
                )
                SELECT tt_id, source_chat_id, source_message_id, '', '', '',
                       site_code, work_type, scheduled_time, received_at, status,
                       assigned_employee_id, eta_minutes, 'legacy', ''
                FROM tt_records
                """
            )
            connection.execute("DROP TABLE tt_records")
            connection.execute("ALTER TABLE tt_records_v2 RENAME TO tt_records")
        tt_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(tt_records)")
        }
        for column, column_type, default in (
            ("source_sender_id", "TEXT", "''"),
            ("sender_name", "TEXT", "''"),
            ("source_group_name", "TEXT", "''"),
            ("source_group_role", "TEXT", "'legacy'"),
            ("issue", "TEXT", "''"),
            ("sending_at", "TEXT", "NULL"),
            ("sending_minutes", "INTEGER", "NULL"),
            ("received_by", "TEXT", "NULL"),
            ("arrival_at", "TEXT", "NULL"),
            ("activity", "TEXT", "NULL"),
            ("activity_employee_name", "TEXT", "NULL"),
            ("completed_at", "TEXT", "NULL"),
            ("completion_minutes", "INTEGER", "NULL"),
            ("completion_sender", "TEXT", "NULL"),
            ("dedupe_key", "TEXT", "NULL"),
        ):
            if column not in tt_columns:
                connection.execute(
                    f"ALTER TABLE tt_records ADD COLUMN {column} "
                    f"{column_type} DEFAULT {default}"
                )

        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_tt_status_received "
            "ON tt_records(status, received_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_tt_tracking_role_site "
            "ON tt_records(source_group_role, site_code, sending_at, completed_at)"
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_tt_dedupe_key "
            "ON tt_records(dedupe_key) WHERE dedupe_key IS NOT NULL"
        )


def record_employee_chat_history(
    employee_id: str,
    chat_id: int,
    message_id: int,
    direction: str,
    content: str,
) -> None:
    if direction not in {"input", "output"}:
        raise ValueError("Chat history direction must be input or output.")
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO employee_chat_history (
                employee_id, chat_id, message_id, direction, content
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (employee_id.strip(), chat_id, message_id, direction, content),
        )


def get_logged_in_employee_id(telegram_user_id: int) -> str | None:
    with connect() as connection:
        row = connection.execute(
            "SELECT employee_id FROM sessions WHERE user_id = ?",
            (telegram_user_id,),
        ).fetchone()
    return row["employee_id"] if row else None


def get_employee_chat_history(
    employee_id: str,
    limit: int = 20,
    offset: int = 0,
) -> list[sqlite3.Row]:
    with connect() as connection:
        return connection.execute(
            """
            SELECT direction, content, created_at
            FROM employee_chat_history
            WHERE employee_id = ? COLLATE NOCASE
            ORDER BY history_id DESC
            LIMIT ? OFFSET ?
            """,
            (employee_id.strip(), max(1, min(limit, 100)), max(0, offset)),
        ).fetchall()


def get_employee_chat_message_ids(employee_id: str, chat_id: int) -> list[int]:
    with connect() as connection:
        return [
            row["message_id"]
            for row in connection.execute(
                """
                SELECT DISTINCT message_id
                FROM employee_chat_history
                WHERE employee_id = ? COLLATE NOCASE AND chat_id = ?
                ORDER BY message_id DESC
                """,
                (employee_id.strip(), chat_id),
            )
        ]


def get_site(site_code: str) -> sqlite3.Row | None:
    requested = normalize_ctg_number(site_code)
    if requested is None:
        return None
    with connect() as connection:
        for row in connection.execute("SELECT * FROM sites"):
            if normalize_ctg_number(row["site_code"]) == requested:
                return row
    return None


def save_site(
    site_code: str,
    site_name: str,
    address: str,
    latitude: float,
    longitude: float,
) -> None:
    code = site_code.strip().upper()
    requested = normalize_ctg_number(code)
    if requested is None:
        raise ValueError("সাইট কোড সঠিক নয়।")
    with connect() as connection:
        existing = next(
            (
                row
                for row in connection.execute("SELECT site_code FROM sites")
                if normalize_ctg_number(row["site_code"]) == requested
            ),
            None,
        )
        if existing:
            connection.execute(
                """
                UPDATE sites
                SET site_name = ?, address = ?, latitude = ?, longitude = ?
                WHERE site_code = ? COLLATE NOCASE
                """,
                (
                    site_name.strip(),
                    address.strip(),
                    latitude,
                    longitude,
                    existing["site_code"],
                ),
            )
        else:
            connection.execute(
                """
                INSERT INTO sites (
                    site_code, site_name, address, latitude, longitude, source_sheet
                ) VALUES (?, ?, ?, ?, ?, 'manual')
                """,
                (code, site_name.strip(), address.strip(), latitude, longitude),
            )


def normalize_ctg_number(value: str) -> str | None:
    match = re.search(r"(\d+)", value or "", flags=re.IGNORECASE)
    if not match:
        return None
    digits = match.group(1).lstrip("0")
    return digits or "0"


def get_site_keys(site_code: str) -> list[sqlite3.Row]:
    requested = normalize_ctg_number(site_code)
    if requested is None:
        return []
    with connect() as connection:
        rows = connection.execute(
            "SELECT id, site_code, key_details, board_location, source_sheet "
            "FROM site_keys"
        ).fetchall()
        matches = [
            row for row in rows
            if normalize_ctg_number(row["site_code"]) == requested
        ]
        return sorted(matches, key=lambda row: (row["source_sheet"], row["key_details"]))


def save_manual_site_key(site_code: str, location: str, power: str) -> None:
    code = site_code.strip().upper()
    with connect() as connection:
        existing = connection.execute(
            """
            SELECT id FROM site_keys
            WHERE site_code = ? COLLATE NOCASE AND source_sheet = 'manual'
            ORDER BY id LIMIT 1
            """,
            (code,),
        ).fetchone()
        if existing:
            connection.execute(
                """
                UPDATE site_keys SET board_location = ?, key_details = ?
                WHERE id = ?
                """,
                (location.strip(), power.strip(), existing["id"]),
            )
        else:
            connection.execute(
                """
                INSERT INTO site_keys (site_code, key_details, board_location, source_sheet)
                VALUES (?, ?, ?, 'manual')
                """,
                (code, power.strip(), location.strip()),
            )


def update_site_key(
    site_code: str,
    location: str,
    power: str,
    key_id: int | None = None,
) -> bool:
    requested = normalize_ctg_number(site_code)
    if requested is None:
        return False
    with connect() as connection:
        if key_id is None:
            rows = connection.execute(
                """
                SELECT id, site_code, source_sheet FROM site_keys
                ORDER BY CASE WHEN source_sheet = 'manual' THEN 0 ELSE 1 END, id
                """
            ).fetchall()
            matching = next(
                (
                    row for row in rows
                    if normalize_ctg_number(row["site_code"]) == requested
                ),
                None,
            )
        else:
            matching = connection.execute(
                """
                SELECT id, site_code FROM site_keys WHERE id = ?
                """,
                (key_id,),
            ).fetchone()
            if (
                matching
                and normalize_ctg_number(matching["site_code"]) != requested
            ):
                matching = None
        if matching is None:
            return False
        connection.execute(
            """
            UPDATE site_keys SET board_location = ?, key_details = ?
            WHERE id = ?
            """,
            (location.strip(), power.strip(), matching["id"]),
        )
    return True


def get_active_employees() -> list[sqlite3.Row]:
    with connect() as connection:
        return connection.execute(
            """
            SELECT employee_id, full_name FROM employees
            WHERE active = 1 ORDER BY full_name COLLATE NOCASE
            """
        ).fetchall()


def record_attendance(
    employee_id: str,
    source: str = "manual",
    marked_at: str | None = None,
) -> bool:
    timestamp = marked_at or datetime.now(BANGLADESH_TIMEZONE).isoformat()
    attendance_date = (
        datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        .astimezone(BANGLADESH_TIMEZONE)
        .date()
        .isoformat()
    )
    with connect() as connection:
        employee = connection.execute(
            """
            SELECT 1 FROM employees
            WHERE employee_id = ? COLLATE NOCASE AND active = 1
            """,
            (employee_id.strip(),),
        ).fetchone()
        if employee is None:
            return False
        cursor = connection.execute(
            """
            INSERT INTO attendance (employee_id, attendance_date, marked_at, source)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(employee_id, attendance_date) DO NOTHING
            """,
            (employee_id.strip(), attendance_date, timestamp, source),
        )
    return cursor.rowcount == 1


def get_today_attendance() -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
    with connect() as connection:
        present = connection.execute(
            """
            SELECT employees.employee_id, employees.full_name, attendance.marked_at,
                   attendance.source
            FROM attendance
            JOIN employees ON employees.employee_id = attendance.employee_id
            WHERE employees.active = 1
              AND attendance.attendance_date = date('now', '+6 hours')
            ORDER BY employees.full_name COLLATE NOCASE
            """
        ).fetchall()
        absent = connection.execute(
            """
            SELECT employee_id, full_name FROM employees
            WHERE active = 1
              AND NOT EXISTS (
                  SELECT 1 FROM attendance
                  WHERE attendance.employee_id = employees.employee_id COLLATE NOCASE
                    AND attendance_date = date('now', '+6 hours')
              )
            ORDER BY full_name COLLATE NOCASE
            """
        ).fetchall()
    return present, absent


def dashboard_counts() -> tuple[int, int, int]:
    with connect() as connection:
        row = connection.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM employees WHERE active = 1),
                (SELECT COUNT(*) FROM employees WHERE active = 1 AND is_on_duty = 1),
                (SELECT COUNT(*) FROM tt_records
                 WHERE date(received_at, 'localtime') = date('now', 'localtime'))
            """
        ).fetchone()
    return int(row[0]), int(row[1]), int(row[2])


def dashboard_status_counts() -> tuple[int, int, int]:
    """অন-ডিউটি, চালু TT এবং GPS/data-সমস্যার সংক্ষিপ্ত count দিন।"""
    with connect() as connection:
        row = connection.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM employees
                 WHERE active = 1 AND is_on_duty = 1),
                (SELECT COUNT(*) FROM tt_records
                 WHERE status IN ('open', 'assigned', 'in_progress')),
                (SELECT COUNT(*) FROM employees
                 WHERE active = 1 AND is_on_duty = 1
                   AND (
                       COALESCE(gps_on, 0) = 0
                       OR COALESCE(data_on, 0) = 0
                       OR updated_at IS NULL
                       OR datetime(updated_at) < datetime('now', '-30 minutes')
                   ))
            """
        ).fetchone()
    return int(row[0]), int(row[1]), int(row[2])


def register_admin_notification_chat(telegram_user_id: int, chat_id: int) -> None:
    """সফল Admin private login-এর chat-এ TT notification পাঠানোর অনুমতি রাখুন।"""
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO admin_notification_chats (telegram_user_id, chat_id)
            VALUES (?, ?)
            ON CONFLICT(telegram_user_id) DO UPDATE SET
                chat_id = excluded.chat_id,
                registered_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (telegram_user_id, chat_id),
        )


def get_admin_notification_chats() -> list[int]:
    with connect() as connection:
        rows = connection.execute(
            "SELECT chat_id FROM admin_notification_chats ORDER BY telegram_user_id"
        ).fetchall()
    return [row["chat_id"] for row in rows]


def get_user_language(telegram_user_id: int) -> str:
    with connect() as connection:
        row = connection.execute(
            "SELECT language FROM user_preferences WHERE telegram_user_id = ?",
            (telegram_user_id,),
        ).fetchone()
    return row["language"] if row and row["language"] in {"bn", "en"} else "en"


def set_user_language(telegram_user_id: int, language: str) -> None:
    if language not in {"bn", "en"}:
        return
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO user_preferences (telegram_user_id, language)
            VALUES (?, ?)
            ON CONFLICT(telegram_user_id) DO UPDATE SET
                language = excluded.language,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (telegram_user_id, language),
        )


def add_employee(employee_id: str, full_name: str) -> None:
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO employees (employee_id, full_name)
            VALUES (?, ?)
            """,
            (employee_id.strip(), full_name.strip()),
        )


def upsert_whatsapp_employee(
    whatsapp_id: str,
    full_name: str,
    mobile: str | None = None,
    photo: bytes | None = None,
) -> str:
    whatsapp_id = whatsapp_id.strip()
    name = full_name.strip() or whatsapp_id
    phone = re.sub(r"\D", "", mobile or "")
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        employee = connection.execute(
            """
            SELECT employee_id FROM employees
            WHERE whatsapp_id = ? COLLATE NOCASE
            """,
            (whatsapp_id,),
        ).fetchone()
        if employee is None and phone:
            employee = next(
                (
                    row
                    for row in connection.execute(
                        """
                        SELECT employee_id, mobile FROM employees
                        WHERE active = 1 AND mobile IS NOT NULL
                        ORDER BY employee_id
                        """
                    )
                    if re.sub(r"\D", "", row["mobile"]) == phone
                ),
                None,
            )

        if employee is None:
            # তালিকা থেকে বসানো প্রোফাইল (WhatsApp যুক্ত হয়নি) নাম হুবহু মিললে সেটাই ব্যবহার
            same_name = [
                row for row in connection.execute(
                    "SELECT employee_id, full_name FROM employees"
                    " WHERE active = 1 AND whatsapp_id IS NULL")
                if row["full_name"].casefold() == name.casefold()
            ]
            employee = same_name[0] if len(same_name) == 1 else None

        if employee is None:
            employee_id = phone or (
                "WA-" + re.sub(r"[^A-Za-z0-9_-]", "_", whatsapp_id)
            )
            employee = connection.execute(
                """
                SELECT employee_id FROM employees
                WHERE employee_id = ? COLLATE NOCASE
                """,
                (employee_id,),
            ).fetchone()
            if employee is None:
                connection.execute(
                    """
                    INSERT INTO employees (
                        employee_id, full_name, mobile, photo, whatsapp_id
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        employee_id,
                        name,
                        phone or None,
                        photo,
                        whatsapp_id,
                    ),
                )
                return employee_id

        employee_id = employee["employee_id"]
        connection.execute(
            """
            UPDATE employees
            SET full_name = ?,
                mobile = COALESCE(?, mobile),
                photo = COALESCE(?, photo),
                whatsapp_id = ?
            WHERE employee_id = ? COLLATE NOCASE
            """,
            (name, phone or None, photo, whatsapp_id, employee_id),
        )
    return employee_id


def update_employee_profile(
    employee_id: str,
    home_address: str,
    designation: str,
    mobile: str,
) -> bool:
    with connect() as connection:
        cursor = connection.execute(
            """
            UPDATE employees
            SET home_address = ?, designation = ?, mobile = ?
            WHERE employee_id = ? COLLATE NOCASE AND active = 1
            """,
            (
                home_address.strip(),
                designation.strip(),
                mobile.strip(),
                employee_id.strip(),
            ),
        )
    return cursor.rowcount > 0


def set_employee_photo(employee_id: str, photo: bytes) -> bool:
    with connect() as connection:
        cursor = connection.execute(
            """
            UPDATE employees SET photo = ?
            WHERE employee_id = ? COLLATE NOCASE AND active = 1
            """,
            (photo, employee_id.strip()),
        )
    return cursor.rowcount > 0


def remove_employee(employee_id: str) -> bool:
    with connect() as connection:
        cursor = connection.execute(
            """
            UPDATE employees
            SET active = 0, is_on_duty = 0
            WHERE employee_id = ? COLLATE NOCASE AND active = 1
            """,
            (employee_id.strip(),),
        )
        if cursor.rowcount > 0:
            connection.execute(
                """
                UPDATE tt_records
                SET status = 'open', assigned_employee_id = NULL, eta_minutes = NULL
                WHERE assigned_employee_id = ? COLLATE NOCASE
                  AND status IN ('assigned', 'in_progress')
                """,
                (employee_id.strip(),),
            )
    return cursor.rowcount > 0


def find_whatsapp_employee(
    whatsapp_id: str,
    mobile: str = "",
    display_name: str = "",
) -> sqlite3.Row | None:
    with closing(connect()) as connection:
        employee = connection.execute(
            """
            SELECT employee_id, full_name FROM employees
            WHERE active = 1 AND whatsapp_id = ? COLLATE NOCASE
            LIMIT 1
            """,
            (whatsapp_id.strip(),),
        ).fetchone()
        if employee:
            return employee
        phone = re.sub(r"\D", "", mobile)
        if phone:
            employees = connection.execute(
                """
                SELECT employee_id, full_name, mobile FROM employees
                WHERE active = 1 AND mobile IS NOT NULL
                """
            ).fetchall()
            employee = next(
                (
                    row for row in employees
                    if re.sub(r"\D", "", row["mobile"] or "") == phone
                ),
                None,
            )
            if employee:
                return employee
        if display_name.strip():
            return connection.execute(
                """
                SELECT employee_id, full_name FROM employees
                WHERE active = 1 AND full_name = ? COLLATE NOCASE
                LIMIT 1
                """,
                (display_name.strip(),),
            ).fetchone()
    return None


def get_live_employees() -> list[sqlite3.Row]:
    with connect() as connection:
        return connection.execute(
            """
            SELECT employee_id, full_name, is_on_duty, latitude, longitude,
                   battery_percent, network_type, data_on, gps_on, site_code,
                   work_type, updated_at,
                   COALESCE(
                       (SELECT tt.site_code FROM tt_records tt
                        WHERE tt.assigned_employee_id = employees.employee_id
                          AND tt.status IN ('assigned', 'in_progress')
                        ORDER BY tt.received_at DESC LIMIT 1),
                       site_code
                   ) AS destination_site_code,
                   (SELECT tt.eta_minutes FROM tt_records tt
                    WHERE tt.assigned_employee_id = employees.employee_id
                      AND tt.status IN ('assigned', 'in_progress')
                    ORDER BY tt.received_at DESC LIMIT 1) AS eta_minutes
            FROM employees
            WHERE active = 1
            ORDER BY full_name COLLATE NOCASE
            """
        ).fetchall()


def get_employee(employee_id: str) -> sqlite3.Row | None:
    with connect() as connection:
        return connection.execute(
            """
            SELECT employee_id, full_name, is_on_duty, latitude, longitude,
                   battery_percent, network_type, data_on, gps_on, site_code,
                   work_type, updated_at, photo, home_address, designation, mobile,
                   whatsapp_id,
                   COALESCE(
                       (SELECT tt.site_code FROM tt_records tt
                        WHERE tt.assigned_employee_id = employees.employee_id
                          AND tt.status IN ('assigned', 'in_progress')
                        ORDER BY tt.received_at DESC LIMIT 1),
                       site_code
                   ) AS destination_site_code,
                   (SELECT tt.eta_minutes FROM tt_records tt
                    WHERE tt.assigned_employee_id = employees.employee_id
                      AND tt.status IN ('assigned', 'in_progress')
                    ORDER BY tt.received_at DESC LIMIT 1) AS eta_minutes
            FROM employees
            WHERE employee_id = ? COLLATE NOCASE AND active = 1
            """,
            (employee_id.strip(),),
        ).fetchone()


def get_employee_attendance(employee_id: str, limit: int = 7) -> list[sqlite3.Row]:
    with connect() as connection:
        return connection.execute(
            """
            SELECT attendance_date, marked_at, source
            FROM attendance
            WHERE employee_id = ? COLLATE NOCASE
            ORDER BY attendance_date DESC
            LIMIT ?
            """,
            (employee_id.strip(), limit),
        ).fetchall()


def get_today_tasks() -> list[sqlite3.Row]:
    with connect() as connection:
        return connection.execute(
            """
            SELECT tasks.employee_id, tasks.task_type, tasks.description, tasks.status,
                   tasks.created_at, employees.full_name
            FROM tasks
            LEFT JOIN employees ON employees.employee_id = tasks.employee_id
            WHERE date(tasks.created_at, 'localtime') = date('now', 'localtime')
            ORDER BY tasks.created_at DESC
            LIMIT 50
            """
        ).fetchall()


def _tracking_dedupe_key(
    site_code: str,
    timestamp: str,
    work_type: str = "TT",
) -> str:
    local_time = _parse_timestamp(timestamp).astimezone(BANGLADESH_TIMEZONE)
    category = (
        "recharge"
        if work_type.strip().casefold() == "recharge"
        else "tt"
    )
    return (
        f"{normalize_tracking_site_code(site_code)}|"
        f"{local_time.strftime('%Y-%m-%dT%H:%M')}|{category}"
    )


def ingest_tt_records(records: Sequence[ParsedTT]) -> list[ParsedTT]:
    """একটি WhatsApp message-এর সব site TT একসাথে সংরক্ষণ ও dedupe করুন।"""
    inserted: list[ParsedTT] = []
    with connect() as connection:
        for record in records:
            dedupe_key = _tracking_dedupe_key(
                record.site_code,
                record.received_at,
                record.work_type,
            )
            existing = connection.execute(
                "SELECT tt_id FROM tt_records WHERE dedupe_key = ?",
                (dedupe_key,),
            ).fetchone()
            if existing is None:
                legacy_rows = connection.execute(
                    """
                    SELECT tt_id, site_code, received_at, work_type
                    FROM tt_records WHERE dedupe_key IS NULL
                    """
                ).fetchall()
                existing = next(
                    (
                        row for row in legacy_rows
                        if _tracking_dedupe_key(
                            row["site_code"],
                            row["received_at"],
                            row["work_type"],
                        ) == dedupe_key
                    ),
                    None,
                )
                if existing is not None:
                    connection.execute(
                        "UPDATE tt_records SET dedupe_key = ? WHERE tt_id = ?",
                        (dedupe_key, existing["tt_id"]),
                    )
            if existing is not None:
                continue
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO tt_records (
                    source_chat_id, source_message_id, source_sender_id,
                    sender_name, source_group_name, site_code, work_type,
                    received_at, source_group_role, issue, dedupe_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.source_chat_id,
                    record.source_message_id,
                    record.source_sender_id,
                    record.sender_name,
                    record.source_group_name,
                    record.site_code,
                    record.work_type,
                    record.received_at,
                    record.source_group_role,
                    record.issue,
                    dedupe_key,
                ),
            )
            if cursor.rowcount == 1:
                inserted.append(record)
    return inserted


def set_tt_recharge_employee(
    source_chat_id: str,
    source_message_id: str,
    site_codes: Sequence[str],
    employee_id: str,
    employee_name: str,
) -> None:
    with closing(connect()) as connection, connection:
        for code in site_codes:
            connection.execute(
                """
                UPDATE tt_records
                SET assigned_employee_id = ?, activity_employee_name = ?
                WHERE source_chat_id = ? AND source_message_id = ?
                  AND site_code = ? COLLATE NOCASE
                """,
                (
                    employee_id,
                    employee_name,
                    source_chat_id,
                    source_message_id,
                    code,
                ),
            )


def create_manual_tt(
    *,
    site_code: str,
    received_at: str,
    caller: str,
    issue: str,
    created_by: str,
) -> bool:
    code = normalize_tracking_site_code(site_code)
    if not re.fullmatch(r"CTG\d+|CG[A-Z]+\d+", code):
        raise ValueError("সাইট কোডটি সঠিক নয়।")
    record = ParsedTT(
        source_chat_id=f"manual:{created_by}",
        source_message_id=f"{code}:{_tracking_dedupe_key(code, received_at, 'TT')}",
        source_sender_id=f"telegram:{created_by}",
        sender_name=caller.strip(),
        source_group_name="Manual TT",
        site_code=site_code.strip().upper(),
        work_type="TT",
        received_at=received_at,
        source_group_role="manual",
        issue=issue.strip(),
    )
    return bool(ingest_tt_records([record]))


def normalize_tracking_site_code(value: str) -> str:
    code = re.sub(r"[\s_-]", "", (value or "").upper())
    match = re.fullmatch(r"CTG[A-Z]*(\d+)", code)
    if match:
        return f"CTG{int(match.group(1))}"
    match = re.fullmatch(r"(CG[A-Z]+?)(\d+)", code)
    if match:
        return f"{match.group(1)}{int(match.group(2))}"
    return code


def save_whatsapp_message(
    *,
    source_chat_id: str,
    source_message_id: str,
    chat_type: str,
    source_group_role: str,
    source_group_name: str,
    source_sender_id: str,
    sender_name: str,
    received_at: str,
    message_text: str,
    site_codes: Sequence[str],
    extracted: dict,
    extraction_provider: str | None,
    is_relevant: bool,
) -> bool:
    codes = list(dict.fromkeys(
        code.strip().upper() for code in site_codes if code.strip()
    ))
    with closing(connect()) as connection, connection:
        cursor = connection.execute(
            """
            INSERT INTO whatsapp_messages (
                source_chat_id, source_message_id, chat_type, source_group_role,
                source_group_name, source_sender_id, sender_name, received_at,
                message_text, site_codes_json, extracted_json,
                extraction_provider, is_relevant
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_chat_id, source_message_id) DO UPDATE SET
                site_codes_json = excluded.site_codes_json,
                extracted_json = CASE
                    WHEN whatsapp_messages.extracted_json = '{}'
                    THEN excluded.extracted_json
                    ELSE whatsapp_messages.extracted_json
                END,
                extraction_provider = COALESCE(
                    whatsapp_messages.extraction_provider,
                    excluded.extraction_provider
                ),
                is_relevant = MAX(whatsapp_messages.is_relevant, excluded.is_relevant)
            """,
            (
                source_chat_id,
                source_message_id,
                chat_type,
                source_group_role,
                source_group_name,
                source_sender_id,
                sender_name,
                received_at,
                message_text,
                json.dumps(codes, ensure_ascii=False),
                json.dumps(extracted, ensure_ascii=False),
                extraction_provider,
                int(is_relevant),
            ),
        )
        for code in codes:
            connection.execute(
                """
                INSERT OR IGNORE INTO whatsapp_message_sites (
                    source_chat_id, source_message_id, site_code, site_code_key
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    source_chat_id,
                    source_message_id,
                    code,
                    normalize_tracking_site_code(code),
                ),
            )
    return cursor.rowcount == 1


def update_tt_from_activity(
    site_code: str,
    event_at: str,
    *,
    arrival_at: str | None = None,
    activity: str | None = None,
    activity_employee_name: str | None = None,
    completion_sender: str | None = None,
    completed: bool = False,
) -> int | None:
    requested = normalize_tracking_site_code(site_code)
    event_local_date = _parse_timestamp(event_at).astimezone(
        BANGLADESH_TIMEZONE
    ).date().isoformat()
    with closing(connect()) as connection, connection:
        candidates = connection.execute(
            """
            SELECT tt_id, site_code FROM tt_records
            WHERE completed_at IS NULL
              AND date(received_at, '+6 hours') = ?
            ORDER BY datetime(received_at), tt_id
            """,
            (event_local_date,),
        ).fetchall()
        ticket = next(
            (
                row for row in candidates
                if normalize_tracking_site_code(row["site_code"]) == requested
            ),
            None,
        )
        if ticket is None:
            return None

        employee_id = None
        if activity_employee_name:
            employee = connection.execute(
                """
                SELECT employee_id FROM employees
                WHERE full_name = ? COLLATE NOCASE AND active = 1
                LIMIT 1
                """,
                (activity_employee_name.strip(),),
            ).fetchone()
            if employee:
                employee_id = employee["employee_id"]
        connection.execute(
            """
            UPDATE tt_records
            SET arrival_at = COALESCE(?, arrival_at),
                activity = COALESCE(?, activity),
                activity_employee_name = COALESCE(?, activity_employee_name),
                assigned_employee_id = COALESCE(assigned_employee_id, ?),
                completed_at = CASE WHEN ? THEN ? ELSE completed_at END,
                completion_minutes = CASE
                    WHEN ? THEN MAX(0, CAST(
                        (julianday(?) - julianday(received_at)) * 1440 AS INTEGER
                    ))
                    ELSE completion_minutes
                END,
                completion_sender = CASE WHEN ? THEN ? ELSE completion_sender END,
                status = CASE WHEN ? THEN 'completed' ELSE status END
            WHERE tt_id = ?
            """,
            (
                arrival_at,
                activity.strip() if activity else None,
                activity_employee_name.strip() if activity_employee_name else None,
                employee_id,
                int(completed),
                event_at,
                int(completed),
                event_at,
                int(completed),
                completion_sender.strip() if completion_sender else None,
                int(completed),
                ticket["tt_id"],
            ),
        )
        return int(ticket["tt_id"])


def get_tt_site_history(site_code: str, day: str) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
    requested = normalize_tracking_site_code(site_code)
    if requested.isdecimal():
        requested = f"CTG{int(requested)}"
    start_local = datetime.fromisoformat(f"{day}T00:00:00").replace(
        tzinfo=BANGLADESH_TIMEZONE
    )
    end_local = start_local + timedelta(days=1)
    start = start_local.astimezone(timezone.utc).isoformat()
    end = end_local.astimezone(timezone.utc).isoformat()
    with closing(connect()) as connection:
        tickets = connection.execute(
            """
            SELECT tt.*, employee.full_name AS employee_name
            FROM tt_records tt
            LEFT JOIN employees employee
                ON employee.employee_id = tt.assigned_employee_id COLLATE NOCASE
            WHERE julianday(tt.received_at) >= julianday(?)
              AND julianday(tt.received_at) < julianday(?)
            ORDER BY datetime(tt.received_at), tt.tt_id
            """,
            (start, end),
        ).fetchall()
        matching_tickets = [
            row for row in tickets
            if normalize_tracking_site_code(row["site_code"]) == requested
        ]
        messages = connection.execute(
            """
            SELECT message.source_chat_id, message.source_message_id,
                   message.source_group_role, message.source_group_name,
                   message.source_sender_id, message.sender_name,
                   message.received_at, message.message_text,
                   message.extracted_json
            FROM whatsapp_messages message
            JOIN whatsapp_message_sites site
              ON site.source_chat_id = message.source_chat_id
             AND site.source_message_id = message.source_message_id
            WHERE site.site_code_key = ?
              AND julianday(message.received_at) >= julianday(?)
              AND julianday(message.received_at) < julianday(?)
            ORDER BY datetime(message.received_at), message.source_chat_id,
                     message.source_message_id
            """,
            (requested, start, end),
        ).fetchall()
    return matching_tickets, messages


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BANGLADESH_TIMEZONE)
    return parsed


def _elapsed_minutes(start: str, end: str) -> int:
    return max(0, int((_parse_timestamp(end) - _parse_timestamp(start)).total_seconds() // 60))


def _area_for_site(site_code: str, site_rows: dict[str, sqlite3.Row]) -> str:
    code = normalize_tracking_site_code(site_code)
    if code.startswith("CGHTZ"):
        return "Hathazari"
    if code.startswith("CGKTL"):
        return "Keranirhat"
    if code.startswith("CGSKT"):
        return "Sitakunda"
    site = site_rows.get(code)
    thana = (site["thana"] or "").strip() if site else ""
    district = (site["district"] or "").strip() if site else ""
    if thana.casefold() in {"hathazari", "hatazari"}:
        return "Hathazari"
    if thana.casefold() == "sitakunda":
        return "Sitakunda"
    if district:
        if district.casefold() in {"chattogram", "chittagong"}:
            return "Chattogram"
        return district
    if thana:
        return thana
    return "Other"


def _get_tt_rows_between(start: str, end: str) -> list[sqlite3.Row]:
    with closing(connect()) as connection:
        return connection.execute(
            """
            SELECT tt.*, employees.full_name AS employee_name
            FROM tt_records tt
            LEFT JOIN employees
                ON employees.employee_id = tt.assigned_employee_id COLLATE NOCASE
            WHERE julianday(tt.received_at) >= julianday(?)
              AND julianday(tt.received_at) < julianday(?)
            ORDER BY datetime(tt.received_at), tt.tt_id
            """,
            (start, end),
        ).fetchall()


def _site_area_index() -> dict[str, sqlite3.Row]:
    with closing(connect()) as connection:
        rows = connection.execute(
            "SELECT site_code, site_name, district, thana FROM sites"
        ).fetchall()
    return {normalize_tracking_site_code(row["site_code"]): row for row in rows}


def mark_tt_sending(
    source_chat_id: str,
    source_message_id: str,
    site_codes: Sequence[str],
    received_at: str,
    received_by: str = "",
) -> tuple[bool, int]:
    """BL group-এর Sending event dedupe করে সবচেয়ে পুরোনো unmatched TT মেলান।"""
    codes = list(dict.fromkeys(
        normalized for normalized in map(normalize_tracking_site_code, site_codes)
        if normalized
    ))
    matched = 0
    with closing(connect()) as connection, connection:
        cursor = connection.execute(
            """
            INSERT INTO tt_sending_events
                (source_chat_id, source_message_id, site_codes, received_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source_chat_id, source_message_id) DO NOTHING
            """,
            (source_chat_id, source_message_id, ",".join(codes), received_at),
        )
        if cursor.rowcount == 0:
            return False, 0

        for code in codes:
            candidates = connection.execute(
                """
                SELECT tt_id, site_code, received_at FROM tt_records
                WHERE source_group_role = 'bl'
                  AND sending_at IS NULL
                ORDER BY datetime(received_at), tt_id
                """,
            ).fetchall()
            row = next(
                (
                    candidate for candidate in candidates
                    if normalize_tracking_site_code(candidate["site_code"]) == code
                ),
                None,
            )
            if row is None:
                continue
            connection.execute(
                """
                UPDATE tt_records
                SET sending_at = ?, sending_minutes = ?, received_by = ?
                WHERE tt_id = ? AND sending_at IS NULL
                """,
                (
                    received_at,
                    _elapsed_minutes(row["received_at"], received_at),
                    received_by.strip() or None,
                    row["tt_id"],
                ),
            )
            matched += 1
        connection.execute(
            """
            UPDATE tt_sending_events SET matched_count = ?
            WHERE source_chat_id = ? AND source_message_id = ?
            """,
            (matched, source_chat_id, source_message_id),
        )
    return True, matched


def mark_metro_tt_completed(
    source_chat_id: str,
    source_message_id: str,
    site_codes: Sequence[str],
    completed_at: str,
    completion_sender: str = "",
) -> tuple[bool, int]:
    """দৈনিক কার্যক্রমের completion event-কে সবচেয়ে পুরোনো খোলা TT-তে মেলান।"""
    codes = list(dict.fromkeys(
        normalized for normalized in map(normalize_tracking_site_code, site_codes)
        if normalized
    ))
    matched = 0
    with closing(connect()) as connection, connection:
        cursor = connection.execute(
            """
            INSERT INTO tt_completion_events
                (source_chat_id, source_message_id, site_codes, completed_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source_chat_id, source_message_id) DO NOTHING
            """,
            (source_chat_id, source_message_id, ",".join(codes), completed_at),
        )
        if cursor.rowcount == 0:
            return False, 0

        for code in codes:
            candidates = connection.execute(
                """
                SELECT tt_id, site_code, received_at FROM tt_records
                WHERE completed_at IS NULL
                  AND date(received_at, '+6 hours') = date(?, '+6 hours')
                ORDER BY datetime(received_at), tt_id
                """,
                (completed_at,),
            ).fetchall()
            row = next(
                (
                    candidate for candidate in candidates
                    if normalize_tracking_site_code(candidate["site_code"]) == code
                ),
                None,
            )
            if row is None:
                continue
            connection.execute(
                """
                UPDATE tt_records
                SET completed_at = ?, completion_minutes = ?,
                    completion_sender = ?, status = 'completed'
                WHERE tt_id = ? AND completed_at IS NULL
                """,
                (
                    completed_at,
                    _elapsed_minutes(row["received_at"], completed_at),
                    completion_sender.strip(),
                    row["tt_id"],
                ),
            )
            matched += 1
        connection.execute(
            """
            UPDATE tt_completion_events SET matched_count = ?
            WHERE source_chat_id = ? AND source_message_id = ?
            """,
            (matched, source_chat_id, source_message_id),
        )
    return True, matched


def get_tt_tracking_summary(
    day: str,
    start_time: str = "00:00:00",
    end_time: str = "23:59:59.999999",
) -> dict:
    """Bangladesh local date/time window-এর TT, Sending ও area summary দিন।"""
    local_start = datetime.fromisoformat(f"{day}T{start_time}").replace(
        tzinfo=BANGLADESH_TIMEZONE
    )
    local_end = datetime.fromisoformat(f"{day}T{end_time}").replace(
        tzinfo=BANGLADESH_TIMEZONE
    )
    start = local_start.astimezone(timezone.utc).isoformat()
    end = local_end.astimezone(timezone.utc).isoformat()
    rows = _get_tt_rows_between(start, end)
    site_areas = _site_area_index()
    records = []
    area_counts: dict[str, int] = {}
    for row in rows:
        record = dict(row)
        record["area"] = _area_for_site(record["site_code"], site_areas)
        site = site_areas.get(normalize_tracking_site_code(record["site_code"]))
        record["site_name"] = (
            site["site_name"] if site and site["site_name"] else record["site_code"]
        )
        records.append(record)
        area_counts[record["area"]] = area_counts.get(record["area"], 0) + 1
    with closing(connect()) as connection:
        event_row = connection.execute(
            """
            SELECT COALESCE(SUM(CASE WHEN matched_count > 0 THEN matched_count ELSE 1 END), 0)
            FROM tt_sending_events
            WHERE julianday(received_at) >= julianday(?)
              AND julianday(received_at) < julianday(?)
            """,
            (start, end),
        ).fetchone()
    matched_sending = sum(1 for record in records if record["sending_at"])
    completed = sum(1 for record in records if record["completed_at"])
    return {
        "day": day,
        "total": len(records),
        "sending": int(event_row[0]),
        "matched_sending": matched_sending,
        "pending": sum(1 for record in records if not record["completed_at"]),
        "completed": completed,
        "areas": dict(sorted(area_counts.items())),
        "records": records,
    }


def get_active_tts() -> list[sqlite3.Row]:
    with connect() as connection:
        return connection.execute(
            """
            SELECT tt.tt_id, tt.site_code, tt.work_type, tt.scheduled_time,
                   tt.received_at, tt.status, tt.assigned_employee_id,
                   tt.eta_minutes, tt.sender_name, tt.source_group_name,
                   tt.source_sender_id, employees.full_name
            FROM tt_records tt
            LEFT JOIN employees
                ON employees.employee_id = tt.assigned_employee_id
            WHERE tt.status IN ('open', 'assigned', 'in_progress')
            ORDER BY tt.received_at DESC
            LIMIT 100
            """
        ).fetchall()


def get_today_tts() -> list[sqlite3.Row]:
    with connect() as connection:
        return connection.execute(
            """
            SELECT tt.*, employees.full_name
            FROM tt_records tt
            LEFT JOIN employees
                ON employees.employee_id = tt.assigned_employee_id
            WHERE date(tt.received_at, '+6 hours') = date('now', '+6 hours')
            ORDER BY tt.received_at DESC
            LIMIT 200
            """,
        ).fetchall()


def assign_tt(tt_id: int, employee_id: str, eta_minutes: int) -> bool:
    with connect() as connection:
        employee = connection.execute(
            "SELECT 1 FROM employees WHERE employee_id = ? COLLATE NOCASE AND active = 1",
            (employee_id.strip(),),
        ).fetchone()
        if employee is None:
            return False
        cursor = connection.execute(
            """
            UPDATE tt_records
            SET assigned_employee_id = ?, eta_minutes = ?, status = 'assigned'
            WHERE tt_id = ? AND status IN ('open', 'assigned', 'in_progress')
            """,
            (employee_id.strip(), eta_minutes, tt_id),
        )
    return cursor.rowcount > 0


def set_office_location(latitude: float, longitude: float) -> None:
    with connect() as connection:
        connection.executemany(
            """
            INSERT INTO settings (setting_key, setting_value)
            VALUES (?, ?)
            ON CONFLICT(setting_key) DO UPDATE SET setting_value = excluded.setting_value
            """,
            (
                ("office_latitude", str(latitude)),
                ("office_longitude", str(longitude)),
            ),
        )


def get_office_location() -> tuple[float, float] | None:
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT setting_key, setting_value
            FROM settings
            WHERE setting_key IN ('office_latitude', 'office_longitude')
            """
        ).fetchall()
    values = {row["setting_key"]: row["setting_value"] for row in rows}
    if "office_latitude" not in values or "office_longitude" not in values:
        return None
    return float(values["office_latitude"]), float(values["office_longitude"])
