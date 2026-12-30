import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv, set_key

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(ENV_FILE)

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
LEGACY_DEFAULT_GEMINI_MODEL = "gemini-2.5-flash-lite"


@dataclass
class Settings:
    bot_token: str
    admin_password: str
    employee_password: str
    master_admin_password: str
    database_path: str


def gemini_model() -> str:
    """নতুন Gemini project-এ পাওয়া যায় এমন Flash-Lite model বেছে নিন."""
    model = os.getenv("GEMINI_MODEL", "").strip()
    if not model or model == LEGACY_DEFAULT_GEMINI_MODEL:
        return DEFAULT_GEMINI_MODEL
    return model


def load_settings() -> Settings:
    """পরিবেশ ভেরিয়েবল থেকে বটের গোপন কনফিগারেশন পড়ুন।"""
    required = {
        "BOT_TOKEN": os.getenv("BOT_TOKEN", "").strip(),
        "ADMIN_PASSWORD": os.getenv("ADMIN_PASSWORD", ""),
        "EMPLOYEE_PASSWORD": os.getenv("EMPLOYEE_PASSWORD", ""),
        "MASTER_ADMIN_PASSWORD": os.getenv("MASTER_ADMIN_PASSWORD", ""),
        "DATABASE_PATH": os.getenv("DATABASE_PATH", "").strip() or "data/operation.db",
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise RuntimeError(
            "Required environment variables are missing: " + ", ".join(missing)
        )

    return Settings(
        bot_token=required["BOT_TOKEN"],
        admin_password=required["ADMIN_PASSWORD"],
        employee_password=required["EMPLOYEE_PASSWORD"],
        master_admin_password=required["MASTER_ADMIN_PASSWORD"],
        database_path=required["DATABASE_PATH"],
    )


def update_password(settings: Settings, env_name: str, new_password: str) -> None:
    """Master Admin-এর অনুমতিতে .env ও চলমান কনফিগারেশন আপডেট করুন।"""
    fields = {
        "ADMIN_PASSWORD": "admin_password",
        "EMPLOYEE_PASSWORD": "employee_password",
        "MASTER_ADMIN_PASSWORD": "master_admin_password",
    }
    if env_name not in fields:
        raise ValueError("অজানা password সেটিং।")
    if len(new_password) < 8 or len(new_password) > 128:
        raise ValueError("পাসওয়ার্ড ৮ থেকে ১২৮ অক্ষরের মধ্যে হতে হবে।")
    if "\n" in new_password or "\r" in new_password:
        raise ValueError("পাসওয়ার্ডে নতুন লাইন ব্যবহার করা যাবে না।")

    set_key(str(ENV_FILE), env_name, new_password, quote_mode="always")
    os.chmod(ENV_FILE, 0o600)
    os.environ[env_name] = new_password
    setattr(settings, fields[env_name], new_password)
