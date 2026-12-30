import json
import logging
import os
import re
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from app.config import gemini_model


logger = logging.getLogger("operation.tt_extractor")
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
MAX_MESSAGE_LENGTH = 12_000
FIELDS = (
    "tt_type",
    "issue",
    "activity",
    "employee",
    "arrival_time",
)
COMPLETION_PATTERN = re.compile(
    r"\b(?:done|completed|complete|finished|resolved|closed)\b|"
    r"(?:কাজ\s*(?:শেষ|সম্পন্ন)|সমস্যা\s*সমাধান)",
    re.IGNORECASE,
)
NEGATED_COMPLETION_PATTERN = re.compile(
    r"\b(?:not|never|still|yet|pending|incomplete)\b.{0,30}"
    r"\b(?:done|completed|complete|finished|resolved|closed)\b|"
    r"(?:কাজ\s*)?(?:শেষ|সম্পন্ন)\s*(?:হয়নি|হয়নি|না)|"
    r"সমস্যা\s*সমাধান\s*(?:হয়নি|হয়নি|না)",
    re.IGNORECASE,
)


def is_explicit_completion(message: str, model_completed: bool = False) -> bool:
    if NEGATED_COMPLETION_PATTERN.search(message):
        return False
    return model_completed or bool(COMPLETION_PATTERN.search(message))


def _api_json(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict:
    request = Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    with urlopen(request, timeout=12) as response:
        payload = json.loads(response.read(1_000_000).decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("AI provider returned a non-object response.")
    return payload


def _prompt(message: str, site_codes: list[str]) -> str:
    return (
        "Extract only facts explicitly written in this WhatsApp message. "
        "Return one JSON object with string fields tt_type, issue, activity, "
        "employee, arrival_time, boolean completed, plus an evidence object "
        "with the same field names. "
        "Each evidence value must be an exact, short substring copied from "
        "the message that supports its field. Use empty strings for absent "
        "string fields. "
        "Set completed to true only when the message explicitly says the work "
        "is done/resolved; otherwise false, with exact evidence or an empty string. "
        "Never infer a site code; these codes were found by a deterministic "
        "parser and are supplied only as context: "
        f"{json.dumps(site_codes)}. Do not include additional keys.\n"
        f"Message:\n{message[:MAX_MESSAGE_LENGTH]}"
    )


def _read_provider_object(content: str) -> dict:
    value = content.strip()
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*|\s*```$", "", value, flags=re.IGNORECASE)
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError("AI extraction did not return a JSON object.")
    return parsed


def _request_gemini(message: str, site_codes: list[str], key: str, model: str) -> dict:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{quote(model, safe='')}:generateContent?key={quote(key, safe='')}"
    )
    result = _api_json(
        url,
        {
            "contents": [{"parts": [{"text": _prompt(message, site_codes)}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        },
        {},
    )
    candidates = result.get("candidates") or []
    parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
    content = next(
        (part.get("text") for part in parts if isinstance(part.get("text"), str)),
        None,
    )
    if content is None:
        raise ValueError("Gemini response did not contain extraction text.")
    return _read_provider_object(content)


def _request_openrouter(
    message: str,
    site_codes: list[str],
    key: str,
    model: str,
) -> dict:
    result = _api_json(
        "https://openrouter.ai/api/v1/chat/completions",
        {
            "model": model,
            "messages": [{"role": "user", "content": _prompt(message, site_codes)}],
            "temperature": 0,
        },
        {
            "Authorization": f"Bearer {key}",
            "HTTP-Referer": "https://github.com/appquotex70-code/OPERATION",
            "X-Title": "OPERATION TT Tracker",
        },
    )
    choices = result.get("choices") or []
    content = (
        choices[0].get("message", {}).get("content")
        if choices and isinstance(choices[0].get("message"), dict)
        else None
    )
    if not isinstance(content, str):
        raise ValueError("OpenRouter response did not contain extraction text.")
    return _read_provider_object(content)


def _supported_fields(raw: dict, message: str) -> dict[str, Any]:
    message_folded = message.casefold()
    evidence = raw.get("evidence")
    if not isinstance(evidence, dict):
        evidence = {}
    cleaned: dict[str, Any] = {
        "tt_type": "",
        "issue": "",
        "activity": "",
        "employee": "",
        "arrival_time": "",
        "completed": False,
    }
    for field in FIELDS:
        value = raw.get(field)
        proof = evidence.get(field)
        if (
            isinstance(value, str)
            and value.strip()
            and isinstance(proof, str)
            and proof.strip()
            and proof.casefold() in message_folded
            and value.strip().casefold() in proof.casefold()
        ):
            cleaned[field] = value.strip()[:1000]
    completion_evidence = evidence.get("completed")
    if (
        raw.get("completed") is True
        and isinstance(completion_evidence, str)
        and completion_evidence.strip()
        and completion_evidence.casefold() in message_folded
        and COMPLETION_PATTERN.search(completion_evidence)
        and not NEGATED_COMPLETION_PATTERN.search(message)
    ):
        cleaned["completed"] = True
    return cleaned


def _legacy_gemini_key() -> str:
    value = os.getenv("GEMINI-api", "").strip()
    if value:
        return value
    try:
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return ""
    except OSError as error:
        logger.warning(
            "Could not read the legacy Gemini setting from bot/.env (%s).",
            type(error).__name__,
        )
        return ""
    for line in lines:
        key, separator, raw_value = line.partition("=")
        if separator and key.strip().removeprefix("export ").strip() == "GEMINI-api":
            value = raw_value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                return value[1:-1]
            return value.partition(" #")[0].strip()
    return ""


def extract_message(message: str, site_codes: list[str]) -> tuple[dict, str | None]:
    """Try configured free-model providers in order, accepting only evidenced fields."""
    gemini_key = (
        os.getenv("GEMINI_API_KEY", "").strip()
        or _legacy_gemini_key()
    )
    openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    providers = []
    if gemini_key:
        providers.append(
            (
                "Gemini",
                lambda: _request_gemini(
                    message,
                    site_codes,
                    gemini_key,
                    gemini_model(),
                ),
            )
        )
    if openrouter_key:
        providers.append(
            (
                "OpenRouter",
                lambda: _request_openrouter(
                    message,
                    site_codes,
                    openrouter_key,
                    os.getenv("OPENROUTER_MODEL", "").strip()
                    or "openrouter/free",
                ),
            )
        )

    empty = _supported_fields({}, message)
    for name, request in providers:
        try:
            return _supported_fields(request(), message), name
        except (
            HTTPError,
            HTTPException,
            URLError,
            TimeoutError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
        ) as error:
            status = getattr(error, "code", None)
            logger.warning(
                "%s extraction failed%s; trying the next configured provider.",
                name,
                f" (HTTP {status})" if status else "",
            )
    return empty, None
