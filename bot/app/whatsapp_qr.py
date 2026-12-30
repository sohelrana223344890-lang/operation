import json
import math
import time
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_DIR = PROJECT_ROOT / "runtime"
QR_IMAGE_PATH = RUNTIME_DIR / "whatsapp-qr.png"
BRIDGE_STATUS_PATH = RUNTIME_DIR / "whatsapp-status.json"
QR_VALID_SECONDS = 20


def load_whatsapp_qr(now: float | None = None) -> tuple[str, Path | None]:
    try:
        status_data = json.loads(BRIDGE_STATUS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "not_ready", None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError("Could not read the WhatsApp bridge status.") from error

    if not isinstance(status_data, dict):
        raise RuntimeError("WhatsApp bridge status must be a JSON object.")

    status = status_data.get("status")
    valid_statuses = {
        "starting",
        "qr",
        "connected",
        "disconnected",
        "logged_out",
    }
    if not isinstance(status, str) or status not in valid_statuses:
        raise RuntimeError("WhatsApp bridge status has an invalid state.")
    if status != "qr":
        return status, None

    generated_at = status_data.get("qr_generated_at")
    if isinstance(generated_at, bool) or not isinstance(generated_at, (int, float)):
        raise RuntimeError("WhatsApp QR status is missing its generation time.")
    if not math.isfinite(generated_at):
        raise RuntimeError("WhatsApp QR generation time is invalid.")

    current_time = time.time() if now is None else now
    age = current_time - generated_at
    if age < 0 or age > QR_VALID_SECONDS:
        return "expired", None
    if not QR_IMAGE_PATH.is_file():
        return "not_ready", None
    return "qr", QR_IMAGE_PATH
