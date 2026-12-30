from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


def keyboard(*rows: tuple[str, ...]) -> ReplyKeyboardMarkup:
    """বাংলা লেবেলসহ সাধারণ reply keyboard তৈরি করুন।"""
    content_rows = [
        tuple(label for label in row if label not in {"⬅️ Back", "🏠 Home"})
        for row in rows
    ]
    content_rows = [row for row in content_rows if row]
    content_rows.append(("⬅️ Back", "🏠 Home"))
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=label) for label in row]
            for row in content_rows
        ],
        resize_keyboard=True,
    )


def home_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("👑 Admin", "👷 Employee"),
        ("📋 Attendance", "🌐 Language"),
    )


def employee_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("📋 Attendance",),
    )


def language_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("বাংলা", "English"),
        ("⬅️ Back", "🏠 Home"),
    )


def admin_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("🔐 Master Admin", "🛠 ON-CALL"),
        ("⬅️ Back", "🏠 Home"),
    )


def normal_admin_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("📍 সাইট", "🗝 চাবি"),
        ("👷 Employee Live", "📋 কাজের তথ্য"),
        ("📋 TT Tracker", "🧭 Movement"),
        ("⬅️ Back", "🏠 Home"),
    )


def tt_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("📋 আজকের TT", "🔍 সাইট কোড দিয়া খোঁজো"),
        ("➕ TT ম্যানুয়াল যোগ", "📥 TT Tracker ডাউনলোড"),
    )


def master_admin_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("🔑 পাসওয়ার্ড পরিবর্তন", "📊 Excel আপলোড"),
        ("👷 Employee পরিচালনা", "🏢 অফিসের অবস্থান"),
        ("📍 সাইট কোড পরিচালনা", "🗝 চাবি পরিচালনা"),
        ("📱 WhatsApp Connect", "📶 WhatsApp Status"),
        ("⛔ WhatsApp বন্ধ", "📥 Site Database ডাউনলোড"),
    )


def employee_admin_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("👥 Employee তালিকা", "📋 Attendance"),
    )


def site_management_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("➕ সাইট কোড যোগ", "✏️ সাইট কোড এডিট"),
        ("🗑 সাইট delete",),
    )


def key_management_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("➕ চাবি যোগ", "✏️ চাবি এডিট"),
    )


def site_edit_fields_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("জায়গার নাম", "ঠিকানা"),
        ("Lat-Long",),
    )


def key_edit_fields_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("অবস্থান", "পাওয়ার তথ্য"),
    )


def attendance_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("✋ ম্যানুয়াল Attendance", "👥 Attendance গ্রুপ কানেক্ট"),
        ("📊 আজকের Attendance",),
    )


def attendance_employee_keyboard(
    employees: list[tuple[str, str]],
) -> ReplyKeyboardMarkup:
    return keyboard(
        *((name,) for _, name in employees),
    )


def password_target_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("🔑 Admin password", "👷 Employee password"),
        ("🔐 Master Admin password",),
        ("⬅️ Back", "🏠 Home"),
    )


def excel_type_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("📍 Site Excel", "🗝 Key Excel"),
        ("⬅️ Back", "🏠 Home"),
    )


def employee_management_keyboard() -> ReplyKeyboardMarkup:
    return keyboard(
        ("➕ Employee যোগ", "➖ Employee বাদ"),
        ("🪪 Employee তথ্য/ছবি",),
        ("⬅️ Back", "🏠 Home"),
    )


def employee_list_keyboard(
    employees: list[tuple[str, str, str]],
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"{status} {name}"[:60],
                callback_data=f"employee:{employee_id}",
            )
        ]
        for employee_id, name, status in employees
    ]
    rows.append(
        [
            InlineKeyboardButton(text="⬅️ Back", callback_data="back"),
            InlineKeyboardButton(text="🏠 Home", callback_data="home"),
        ]
    )
    return InlineKeyboardMarkup(
        inline_keyboard=rows
    )


def tt_list_keyboard(
    tickets: list[tuple[int, str, str, str, int | None]],
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=(
                    f"{site_code} · {work_type} · "
                    f"{employee_name or 'Assign pending'}"
                    f"{f' · {eta}m' if eta is not None else ''}"
                )[:64],
                callback_data=f"tt:{tt_id}",
            )
        ]
        for tt_id, site_code, work_type, employee_name, eta in tickets
    ]
    rows.append(
        [
            InlineKeyboardButton(text="⬅️ Back", callback_data="back"),
            InlineKeyboardButton(text="🏠 Home", callback_data="home"),
        ]
    )
    return InlineKeyboardMarkup(
        inline_keyboard=rows
    )


def site_detail_keyboard(
    site_code: str,
    latitude: float,
    longitude: float,
) -> InlineKeyboardMarkup:
    maps_url = f"https://www.google.com/maps/search/?api=1&query={latitude},{longitude}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🗺 Maps-এ খোলো", url=maps_url),
                InlineKeyboardButton(
                    text="🔑 চাবির তথ্য",
                    callback_data=f"sitekeys:{site_code}",
                ),
            ],
            [
                InlineKeyboardButton(text="⬅️ Back", callback_data="back"),
                InlineKeyboardButton(text="🏠 Home", callback_data="home"),
            ],
        ]
    )
