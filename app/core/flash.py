from collections.abc import MutableMapping
from typing import Any


FLASH_SESSION_KEY = "flash_messages"
FLASH_CATEGORIES = frozenset({"success", "error", "info"})


def add_flash(
    session: MutableMapping[str, Any],
    message: str,
    category: str = "success",
) -> None:
    """Queue one short message for the next rendered page."""
    if not isinstance(message, str) or not message.strip():
        return
    normalized_category = category if category in FLASH_CATEGORIES else "info"
    messages = session.get(FLASH_SESSION_KEY)
    if not isinstance(messages, list):
        messages = []
    messages.append(
        {
            "message": message.strip(),
            "category": normalized_category,
        }
    )
    session[FLASH_SESSION_KEY] = messages


def pop_flash_messages(
    session: MutableMapping[str, Any],
) -> list[dict[str, str]]:
    """Return and clear queued flash messages from the current session."""
    messages = session.pop(FLASH_SESSION_KEY, [])
    if not isinstance(messages, list):
        return []

    result: list[dict[str, str]] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        message = item.get("message")
        if not isinstance(message, str) or not message:
            continue
        category = item.get("category")
        result.append(
            {
                "message": message,
                "category": category
                if category in FLASH_CATEGORIES
                else "info",
            }
        )
    return result
