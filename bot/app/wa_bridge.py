"""WhatsApp bridge: Telegram বট চালু হওয়ার পরেই চলে, বট থেকেই নিয়ন্ত্রণ হয়।"""
import asyncio
import logging
import os
from pathlib import Path

from aiogram.types import FSInputFile

from app.database import get_admin_notification_chats
from app.whatsapp_qr import BRIDGE_STATUS_PATH, PROJECT_ROOT, load_whatsapp_qr

SCRIPT = PROJECT_ROOT / "whatsapp_bridge" / "src" / "listener.js"
_process: asyncio.subprocess.Process | None = None
_qr_chats: dict[int, float] = {}
_lifecycle_lock = asyncio.Lock()
_wanted = False  # বন্ধ বাটন চাপার পর watcher যেন আবার চালু না করে


def session_dir() -> Path:
    configured = os.getenv("WHATSAPP_SESSION_DIR", "").strip()
    return Path(configured) if configured else PROJECT_ROOT / "whatsapp_bridge" / ".session"


def running() -> bool:
    return _process is not None and _process.returncode is None


def status() -> str:
    if not running():
        return "stopped"
    try:
        return load_whatsapp_qr()[0]
    except RuntimeError:
        return "not_ready"


def connected() -> bool:
    return status() == "connected"


async def start() -> None:
    global _process, _wanted
    _wanted = True
    async with _lifecycle_lock:
        if not running():
            BRIDGE_STATUS_PATH.unlink(missing_ok=True)
            _process = await asyncio.create_subprocess_exec(
                "node",
                str(SCRIPT),
                cwd=str(PROJECT_ROOT),
            )


async def stop() -> None:
    global _process, _wanted
    _wanted = False
    _qr_chats.clear()
    async with _lifecycle_lock:
        process = _process
        if process and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 10)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        if _process is process:
            _process = None


async def request_qr(chat_id: int) -> None:
    """৫ মিনিট পর্যন্ত প্রতিটা নতুন QR এই chat-এ পাঠানো হবে।"""
    _qr_chats[chat_id] = asyncio.get_running_loop().time() + 300
    await start()


async def watch(bot) -> None:
    previous, last_qr, message_ids = "stopped", 0.0, {}
    while True:
        await asyncio.sleep(3)
        try:
            now = status()
            loop_time = asyncio.get_running_loop().time()
            for chat, until in list(_qr_chats.items()):
                if loop_time > until:
                    del _qr_chats[chat]
                    await bot.send_message(
                        chat,
                        "❌ কানেক্ট হয় নাই (সময় শেষ)। আবার WhatsApp Connect চাপুন।",
                    )
            if _wanted and not running():
                await start()  # crash করলে আবার চালু
            if now == "qr":
                path = load_whatsapp_qr()[1]
                stamp = path.stat().st_mtime if path else 0
                if path and stamp != last_qr:
                    last_qr = stamp
                    for chat in tuple(_qr_chats):
                        if chat in message_ids:
                            try:
                                await bot.delete_message(chat, message_ids[chat])
                            except Exception:
                                pass
                        sent = await bot.send_photo(chat, FSInputFile(path), caption=(
                            "WhatsApp → Linked devices → Link a device দিয়ে এখনই স্ক্যান করুন। "
                            "মেয়াদ শেষ হলে নতুন QR নিজে আসবে।"))
                        message_ids[chat] = sent.message_id
            if now == "connected" and previous != "connected":
                for chat in tuple(_qr_chats):
                    await bot.send_message(chat, "✅ WhatsApp কানেক্ট হইছে")
                _qr_chats.clear()
            elif now == "logged_out" and previous != "logged_out":
                for chat in get_admin_notification_chats():
                    await bot.send_message(
                        chat,
                        "❌ WhatsApp logout হইছে। আবার WhatsApp Connect চাপুন।",
                    )
            previous = now
        except Exception:
            logging.exception("WhatsApp status watcher error")
