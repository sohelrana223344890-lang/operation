"""Render health check + Android অ্যাপের /api/login ও /api/location."""
import hashlib
import hmac
import math
import os
import time
from contextlib import closing
from datetime import datetime, timezone

from aiohttp import web

from app.database import connect, get_employee


def _token(settings, employee_id: str) -> str:
    secret = f"{settings.bot_token}|{settings.employee_password}".encode()
    return hmac.new(secret, employee_id.lower().encode(), hashlib.sha256).hexdigest()


async def start_server(settings) -> web.AppRunner:
    failures: dict[str, list[float]] = {}

    async def health(_):
        return web.Response(text="OK")

    async def login(request):
        try:
            body = await request.json()
            employee_id, pin = str(body["employee_id"]).strip(), str(body["pin"])
        except (ValueError, KeyError, TypeError):
            return web.json_response({"error": "bad request"}, status=400)
        recent = [t for t in failures.get(employee_id.lower(), []) if time.time() - t < 300]
        if len(recent) >= 5:
            return web.json_response({"error": "try later"}, status=429)
        employee = get_employee(employee_id)
        if employee is None or not hmac.compare_digest(pin.encode(), settings.employee_password.encode()):
            failures[employee_id.lower()] = recent + [time.time()]
            return web.json_response({"error": "unauthorized"}, status=401)
        real_id = employee["employee_id"]
        return web.json_response(
            {"access_token": f"{real_id}:{_token(settings, real_id)}", "employee_id": real_id})

    async def location(request):
        employee_id, _, signature = request.headers.get("Authorization", "").removeprefix(
            "Bearer ").rpartition(":")
        if not employee_id or not hmac.compare_digest(
                signature.encode(), _token(settings, employee_id).encode()) or get_employee(employee_id) is None:
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            body = await request.json()
            lat, lon = float(body["lat"]), float(body["lon"])
            battery = int(body.get("battery_percent", -1))
            at = datetime.fromisoformat(str(body["timestamp"]).replace("Z", "+00:00"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            if not (math.isfinite(lat) and math.isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return web.json_response({"error": "bad request"}, status=400)
        stamp = min(at.astimezone(timezone.utc), datetime.now(timezone.utc)).isoformat()
        with closing(connect()) as db, db:
            db.execute(  # অফলাইনে জমা থাকা পুরনো পয়েন্ট নতুনটাকে মুছবে না
                "UPDATE employees SET latitude=?, longitude=?, battery_percent=?, network_type=?,"
                " data_on=?, gps_on=?, updated_at=?, is_on_duty=1 WHERE employee_id=? COLLATE NOCASE"
                " AND (updated_at IS NULL OR updated_at < ?)",
                (lat, lon, battery if 0 <= battery <= 100 else None,
                 str(body.get("network_type", ""))[:20], int(bool(body.get("data_on"))),
                 int(bool(body.get("gps_on"))), stamp, employee_id, stamp))
        return web.json_response({"ok": True})

    app = web.Application(client_max_size=64 * 1024)
    app.add_routes([web.get("/", health), web.get("/health", health),
                    web.post("/api/login", login), web.post("/api/location", location)])
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "") or 10000)).start()
    return runner
