import base64
import binascii
import json
import logging
import sys
from typing import Any

from app.database import initialize_database, upsert_whatsapp_employee


logger = logging.getLogger("operation.employee_sync_worker")
MAX_PHOTO_BYTES = 5 * 1024 * 1024


def non_empty_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} অবশ্যই non-empty text হতে হবে।")
    return value.strip()


def main() -> int:
    payload = json.load(sys.stdin)
    if not isinstance(payload, dict) or not isinstance(payload.get("employees"), list):
        raise ValueError("Bridge input-এ employees তালিকা থাকতে হবে।")
    initialize_database()

    saved: list[str] = []
    for item in payload["employees"]:
        if not isinstance(item, dict):
            raise ValueError("প্রতিটি employee record JSON object হতে হবে।")
        whatsapp_id = non_empty_text(item.get("whatsapp_id"), "whatsapp_id")
        name = non_empty_text(item.get("name"), "name")
        mobile = item.get("mobile")
        if mobile is not None and not isinstance(mobile, str):
            raise ValueError("mobile text হতে হবে।")
        photo_value = item.get("photo_base64")
        photo = None
        if photo_value is not None:
            if not isinstance(photo_value, str):
                raise ValueError("photo_base64 text হতে হবে।")
            try:
                photo = base64.b64decode(photo_value, validate=True)
            except (binascii.Error, ValueError) as error:
                raise ValueError("Employee photo data সঠিক নয়।") from error
            if len(photo) > MAX_PHOTO_BYTES:
                raise ValueError("Employee photo ৫ MB-এর বেশি হতে পারবে না।")
        saved.append(
            upsert_whatsapp_employee(
                whatsapp_id=whatsapp_id,
                full_name=name,
                mobile=mobile,
                photo=photo,
            )
        )

    print(
        json.dumps({"status": "saved", "employee_ids": saved}),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    try:
        raise SystemExit(main())
    except (json.JSONDecodeError, ValueError) as error:
        logger.error("%s", error)
        raise SystemExit(2) from error
