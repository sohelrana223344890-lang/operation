"""রাস্তা ধরা দূরত্ব ও সময় (OSRM)। লাইভ ট্রাফিক ধরা হয় না।"""
import logging
import os

DEFAULT_URL = "https://router.project-osrm.org"


def parse(data) -> tuple[float, int] | None:
    try:
        if data["code"] != "Ok":
            return None
        route = data["routes"][0]
        return route["distance"] / 1000, max(1, round(route["duration"] / 60))
    except (KeyError, IndexError, TypeError):
        return None


async def road_eta(lat_a, lon_a, lat_b, lon_b) -> tuple[float, int] | None:
    """(km, মিনিট); না পাওয়া গেলে None। OSRM_URL=off দিলে বন্ধ।"""
    base = os.getenv("OSRM_URL", "").strip() or DEFAULT_URL
    if base.lower() == "off":
        return None
    try:
        from aiohttp import ClientSession, ClientTimeout

        url = f"{base.rstrip('/')}/route/v1/driving/{lon_a},{lat_a};{lon_b},{lat_b}"
        async with ClientSession(timeout=ClientTimeout(total=5)) as session:
            async with session.get(url, params={"overview": "false"}) as response:
                return parse(await response.json()) if response.status == 200 else None
    except Exception as error:  # নেটওয়ার্ক সমস্যা হলে সরলরেখার হিসাব দেখানো হবে
        logging.warning("Road ETA failed: %s", type(error).__name__)
        return None
