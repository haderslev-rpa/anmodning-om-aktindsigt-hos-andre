"""Små fælles funktioner til tekst, tid og gemte checkpoints."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


def required_text(data: dict[str, Any], key: str) -> str:
    value = str(data.get(key) or "").strip()
    if not value:
        raise ValueError(f"Oplysningerne mangler feltet {key!r}.")
    return value


def parse_utc_datetime(value: object, field_name: str) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"Tidspunktet {field_name!r} mangler.")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"Tidspunktet {field_name!r} er ugyldigt: {value!r}.") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _har_state(item, state):
    # update_item_data tilføjer et tidsstempel. Match hele state-teksten.
    return any(
        isinstance(value, str) and (value == state or value[:-20] == state)
        for value in item.data.get("state", [])
    )
